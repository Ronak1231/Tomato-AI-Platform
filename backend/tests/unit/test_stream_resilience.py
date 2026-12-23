"""Streaming resilience: everything up to the first chunk, and cleanup at every point.

No network beyond loopback sockets, and no real keys.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx2
import openai
import pytest
import uvicorn
from fakes import MemoryLedger
from openai import AsyncOpenAI

from gateway import chat
from gateway.auth import generate_key, hash_key
from gateway.config import Settings
from gateway.db import KeyRecord
from gateway.errors import ApiError
from gateway.execution import PrimedStream, ResilientExecutor
from gateway.main import create_app
from gateway.providers import Provider, ProviderRegistry
from gateway.resilience import (
    BreakerConfig,
    CircuitBreakers,
    CircuitState,
    Failure,
    FailureKind,
)
from gateway.schemas import ChatRequest

PEPPER = "unit-test-pepper-" + "x" * 32
LIMIT = 5  # seconds: only stops a broken test from hanging
REQUEST = httpx2.Request("POST", "https://provider.invalid/v1/chat/completions")
HANG: Any = "hang"


def status_error(status: int) -> openai.APIStatusError:
    response = httpx2.Response(status, request=REQUEST)
    return openai.APIStatusError("boom", response=response, body=None)


class FakeStream:
    """Yields its items in order. An exception is raised; HANG never returns."""

    def __init__(self, *items: Any) -> None:
        self.items = items
        self.closed = False
        self.waiting = asyncio.Event()

    async def __aiter__(self) -> AsyncIterator[Any]:
        for item in self.items:
            if item == HANG:
                self.waiting.set()
                await asyncio.Event().wait()
            if isinstance(item, Exception):
                raise item
            yield item

    async def close(self) -> None:
        self.closed = True


class Scripted(Provider):
    """Each call takes the next outcome: an exception, HANG or a FakeStream."""

    def __init__(self, name: str, *outcomes: Any) -> None:
        super().__init__(name, None, [f"m-{name}"])  # type: ignore[arg-type]
        self.outcomes = list(outcomes)
        self.calls: list[str] = []
        self.started = asyncio.Event()

    async def stream(self, params: dict[str, Any], request_id: str) -> Any:
        self.calls.append(params["model"])
        self.started.set()
        outcome = self.outcomes.pop(0) if self.outcomes else FakeStream("ok")
        if outcome == HANG:
            await asyncio.Event().wait()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


async def no_wait(_: float) -> None:
    return None


def executor(attempt: float = 10, deadline: float = 30, threshold: int = 5, **kw: Any) -> Any:
    kw.setdefault("sleep", no_wait)
    breakers = CircuitBreakers(BreakerConfig(failure_threshold=threshold), kw.get("clock") or now)
    return ResilientExecutor(attempt, deadline, breakers=breakers, **kw)


def now() -> float:
    return asyncio.get_running_loop().time()


async def open_stream(run: ResilientExecutor, *providers: Scripted) -> PrimedStream:
    candidates: list[tuple[Provider, str]] = [(p, p.models[0]) for p in providers]
    return await run.open_stream(candidates, {"messages": []}, "req-1")


async def drain(stream: PrimedStream) -> list[Any]:
    try:
        return [chunk async for chunk in stream]
    finally:
        await stream.close()


@pytest.mark.parametrize("on_open", [True, False])
async def test_failure_before_the_first_chunk_is_retried(on_open: bool) -> None:
    broken = FakeStream(status_error(500))
    first = Scripted("a", status_error(500) if on_open else broken)
    second = Scripted("b")
    assert await drain(await open_stream(executor(), first, second)) == ["ok"]
    assert (len(first.calls), len(second.calls)) == (2, 0)
    assert on_open or broken.closed


async def test_falls_back_with_the_other_providers_model() -> None:
    failed = [FakeStream(status_error(503)), FakeStream(status_error(503))]
    first, second = Scripted("a", *failed), Scripted("b")
    assert await drain(await open_stream(executor(), first, second)) == ["ok"]
    assert first.calls == ["m-a", "m-a"] and second.calls == ["m-b"]
    assert all(stream.closed for stream in failed)


async def test_attempts_stay_bounded() -> None:
    providers = [Scripted(n, *[status_error(500)] * 3) for n in "abc"]
    with pytest.raises(ApiError) as caught:
        await open_stream(executor(), *providers)
    assert caught.value.status == 502
    assert [len(p.calls) for p in providers] == [2, 2, 0]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
async def test_some_failures_do_not_fall_back(status: int) -> None:
    first, second = Scripted("a", status_error(status)), Scripted("b")
    with pytest.raises(ApiError):
        await open_stream(executor(), first, second)
    assert (len(first.calls), len(second.calls)) == (1, 0)


async def test_empty_stream_is_invalid_and_falls_back() -> None:
    empty = FakeStream()
    first, second = Scripted("a", empty), Scripted("b")
    assert await drain(await open_stream(executor(), first, second)) == ["ok"]
    assert empty.closed and (len(first.calls), len(second.calls)) == (1, 1)


async def test_failure_after_the_first_chunk_is_final_and_counts() -> None:
    run = executor(threshold=1)
    stream = FakeStream("one", status_error(500))
    first, second = Scripted("a", stream), Scripted("b")
    with pytest.raises(openai.APIStatusError):
        await drain(await open_stream(run, first, second))
    assert (len(first.calls), len(second.calls)) == (1, 0) and stream.closed
    assert run.breakers.get("a").state is CircuitState.OPEN


async def test_success_is_recorded_when_the_stream_ends() -> None:
    run = executor(threshold=2)
    circuit = run.breakers.get("a")
    earlier, later = circuit.acquire(), circuit.acquire()
    assert earlier is not None and later is not None
    primed = await open_stream(run, Scripted("a", FakeStream("one", "two")))
    earlier.failed(Failure(FailureKind.SERVER_ERROR))
    assert await drain(primed) == ["one", "two"]  # resets the failure count
    later.failed(Failure(FailureKind.SERVER_ERROR))
    assert circuit.state is CircuitState.CLOSED


async def test_a_stream_closed_early_gives_the_breaker_no_verdict() -> None:
    run = executor(threshold=1)
    stream = FakeStream("one", status_error(500))
    primed = await open_stream(run, Scripted("a", stream))
    await primed.close()
    with pytest.raises(openai.APIStatusError):
        async for _ in primed:
            pass
    assert stream.closed and run.breakers.get("a").state is CircuitState.CLOSED


async def half_open(run: ResilientExecutor, clock: list[float]) -> None:
    with pytest.raises(ApiError):
        await open_stream(run, Scripted("a", status_error(500)))
    assert run.breakers.get("a").state is CircuitState.OPEN
    clock[0] += 30


async def test_probe_succeeds_at_the_first_chunk() -> None:
    clock = [1000.0]
    run = executor(threshold=1, clock=lambda: clock[0])
    await half_open(run, clock)
    primed = await open_stream(run, Scripted("a", FakeStream("one", HANG)))
    assert run.breakers.get("a").state is CircuitState.CLOSED
    await primed.close()


@pytest.mark.parametrize("stage", ["opening", "first_chunk", "backoff"])
async def test_cancellation_releases_the_stream_and_permit(stage: str) -> None:
    clock = [1000.0]
    waiting = asyncio.Event()
    block = False

    async def sleep(_: float) -> None:
        if block:
            waiting.set()
            await asyncio.Event().wait()

    run = executor(threshold=1 if stage != "backoff" else 5, clock=lambda: clock[0], sleep=sleep)
    if stage != "backoff":
        await half_open(run, clock)
    block = True
    stream = FakeStream(HANG)
    outcome = {"opening": HANG, "first_chunk": stream, "backoff": status_error(500)}[stage]
    first, second = Scripted("a", outcome), Scripted("b")
    task = asyncio.create_task(open_stream(run, first, second))
    ready = {"opening": first.started, "first_chunk": stream.waiting, "backoff": waiting}[stage]
    async with asyncio.timeout(LIMIT):
        await ready.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert (len(first.calls), len(second.calls)) == (1, 0)
    assert stage != "first_chunk" or stream.closed
    assert run.breakers.get("a").acquire() is not None  # the probe slot is free
    assert asyncio.all_tasks() == {asyncio.current_task()}


async def test_hung_first_chunk_times_out_and_falls_back() -> None:
    hung = FakeStream(HANG)
    first, second = Scripted("a", hung), Scripted("b")
    assert await drain(await open_stream(executor(attempt=0.05), first, second)) == ["ok"]
    assert hung.closed and len(second.calls) == 1


async def test_deadline_bounds_the_wait_for_a_first_chunk() -> None:
    hung = FakeStream(HANG)
    first, second = Scripted("a", hung), Scripted("b")
    with pytest.raises(ApiError) as caught:
        await open_stream(executor(deadline=0.05), first, second)
    assert caught.value.status == 504 and hung.closed and not second.calls


async def test_neither_time_limit_applies_after_the_first_chunk() -> None:
    class Slow(FakeStream):
        async def __aiter__(self) -> AsyncIterator[Any]:
            yield "one"
            await asyncio.sleep(0.15)
            yield "two"

    run = executor(attempt=0.05, deadline=0.1)
    assert await drain(await open_stream(run, Scripted("a", Slow()))) == ["one", "two"]


async def test_open_circuits_are_unavailable() -> None:
    run = executor(threshold=1)
    first = Scripted("a", status_error(500))
    with pytest.raises(ApiError):
        await open_stream(run, first)
    with pytest.raises(ApiError) as caught:
        await open_stream(run, first)
    assert caught.value.code == "provider_unavailable" and len(first.calls) == 1


async def test_stream_is_closed_if_cancelled_before_the_response_owns_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def cancelled_on_return(receive: Any, operation: Any) -> Any:
        await operation()
        raise asyncio.CancelledError

    monkeypatch.setattr(chat, "run_until_disconnect", cancelled_on_return)
    stream = FakeStream("one")
    registry = ProviderRegistry()
    registry.register(Scripted("a", stream))
    settings = Settings(_env_file=None, postgres_password="x", redis_password="x")
    state = SimpleNamespace(
        providers=registry, executor=executor(), settings=settings, ledger=MemoryLedger()
    )
    request: Any = SimpleNamespace(app=SimpleNamespace(state=state), receive=None)
    body = ChatRequest(model="m-a", messages=[{"role": "user", "content": "x"}], stream=True)
    key = KeyRecord(uuid.uuid4(), "h", True, uuid.uuid4(), True)
    with pytest.raises(asyncio.CancelledError):
        await chat.chat_completions(body, request, key)
    assert stream.closed


# End to end: a real Uvicorn server (ASGI 2.3) and the real SDK, against a fake provider.

TOOL_DELTA = {
    "tool_calls": [
        {
            "index": 0,
            "id": "call_1",
            "type": "function",
            "function": {"name": "f", "arguments": '{"a":'},
        }
    ]
}


def event(delta: dict[str, Any]) -> bytes:
    chunk = {
        "id": "c",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
    }
    return f"data: {json.dumps(chunk)}\n\n".encode()


class Upstream:
    """mode: ok, error, empty, no_headers, no_chunk, one_then_hang or one_then_cut."""

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.requests = 0
        self.ready = asyncio.Event()
        self.closed = asyncio.Event()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                await read_head_and_body(reader)
                self.requests += 1
                if not await self.answer(reader, writer):
                    return
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.closed.set()
            writer.close()

    async def answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
        if self.mode == "no_headers":
            self.ready.set()
            await reader.read()  # returns when the gateway closes the connection
            return False
        if self.mode == "error":
            writer.write(b"HTTP/1.1 500 X\r\nContent-Length: 0\r\n\r\n")
            return True
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n"
        )

        def send(data: bytes) -> None:
            writer.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")

        if self.mode.startswith("one_"):
            send(event(TOOL_DELTA))
        if self.mode in ("no_chunk", "one_then_hang"):
            await writer.drain()
            self.ready.set()
            await reader.read()
            return False
        if self.mode == "one_then_cut":
            await writer.drain()
            return False  # closed without the final chunk of the body
        if self.mode == "ok":
            send(event(TOOL_DELTA))
        send(b"data: [DONE]\n\n")
        writer.write(b"0\r\n\r\n")
        await writer.drain()
        return True


async def read_head_and_body(reader: asyncio.StreamReader) -> None:
    head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
    length = next(
        int(line.split(":")[1]) for line in head.split("\r\n") if line.startswith("content-length")
    )
    await reader.readexactly(length)


class Store:
    def __init__(self) -> None:
        self.key, prefix = generate_key()
        record = KeyRecord(uuid.uuid4(), hash_key(self.key, PEPPER), True, uuid.uuid4(), True)
        self.keys = {prefix: record}

    async def find_key(self, prefix: str) -> KeyRecord | None:
        return self.keys.get(prefix)

    async def touch_key(self, key_id: uuid.UUID) -> None:
        return None


class Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.ready = asyncio.Event()

    async def startup(self, sockets: Any = None) -> None:
        await super().startup(sockets=sockets)
        self.ready.set()


class Stack:
    app: Any
    upstreams: dict[str, Upstream]
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    finished: asyncio.Queue[int]
    spec_versions: list[str]
    key: str

    def send(self, **extra: Any) -> None:
        body = json.dumps(
            {"model": "m-openai", "messages": [{"role": "user", "content": "x"}], "stream": True}
            | extra
        )
        self.writer.write(
            f"POST /v1/chat/completions HTTP/1.1\r\nHost: test\r\nConnection: close\r\n"
            f"Authorization: Bearer {self.key}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n\r\n{body}".encode()
        )


@asynccontextmanager
async def stack(openai_mode: str, groq_mode: str = "ok") -> AsyncIterator[Stack]:
    run = Stack()
    run.upstreams = {"openai": Upstream(openai_mode), "groq": Upstream(groq_mode)}
    listeners = []
    registry = ProviderRegistry()
    for name, upstream in run.upstreams.items():
        listener = await asyncio.start_server(upstream.handle, "127.0.0.1", 0)
        listeners.append(listener)
        port = listener.sockets[0].getsockname()[1]
        client = AsyncOpenAI(
            api_key="k", base_url=f"http://127.0.0.1:{port}/v1", max_retries=0, timeout=10
        )
        registry.register(Provider(name, client, [f"m-{name}"]))
    app = create_app(
        Settings(
            _env_file=None,
            postgres_password="x",
            redis_password="x",
            api_key_pepper=PEPPER,
            fallback_models={"m-openai": {"groq": {"model": "m-groq"}}},
        )
    )
    run.app, run.finished, run.spec_versions = app, asyncio.Queue(), []

    async def observed(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        run.spec_versions.append(scope["asgi"]["spec_version"])
        status = 0

        async def capture(message: Any) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        await app(scope, receive, capture)
        run.finished.put_nowait(status)

    # The shutdown limit makes a request that never ends fail its test instead of hanging it.
    config = uvicorn.Config(
        observed, host="127.0.0.1", port=0, log_config=None, timeout_graceful_shutdown=1
    )
    server = Server(config)
    serving = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(LIMIT):
            await server.ready.wait()
        store = Store()
        app.state.store, app.state.providers, run.key = store, registry, store.key
        port = server.servers[0].sockets[0].getsockname()[1]
        run.reader, run.writer = await asyncio.open_connection("127.0.0.1", port)
        yield run
        run.writer.close()
    finally:
        server.should_exit = True
        await serving
        await registry.aclose()
        for listener in listeners:
            listener.close()


def half_open_breaker(run: Stack) -> None:
    """Makes the next openai call a probe, so that a permit left held is visible."""
    circuit = run.app.state.executor.breakers.get("openai")
    circuit._move_to(CircuitState.HALF_OPEN)


def request_tasks() -> set[str]:
    wanted = ("_wait_for_disconnect", "open_stream", "stream_response", "listen_for_disconnect")
    names = {getattr(t.get_coro(), "__qualname__", "") for t in asyncio.all_tasks()}
    return {name for name in names if any(part in name for part in (*wanted, "wrap"))}


@pytest.mark.parametrize("mode", ["no_headers", "no_chunk", "one_then_hang"])
async def test_http_disconnect_closes_the_stream_and_frees_the_probe(mode: str) -> None:
    async with stack(mode) as run:
        half_open_breaker(run)
        async with asyncio.timeout(LIMIT):
            run.send()
            await run.upstreams["openai"].ready.wait()
            if mode == "one_then_hang":
                await run.reader.readuntil(b"call_1")
            run.writer.close()
            await run.upstreams["openai"].closed.wait()
            status = await run.finished.get()
        assert run.spec_versions == ["2.3"]
        assert status == (200 if mode == "one_then_hang" else 499)
        assert run.upstreams["openai"].requests == 1 and run.upstreams["groq"].requests == 0
        assert run.app.state.executor.breakers.get("openai").acquire() is not None
        assert not request_tasks()


async def test_http_disconnect_during_backoff_stops_the_retry() -> None:
    waiting = asyncio.Event()

    async def sleep(_: float) -> None:
        waiting.set()
        await asyncio.Event().wait()

    async with stack("error") as run:
        run.app.state.executor = ResilientExecutor(60, 90, sleep=sleep)
        async with asyncio.timeout(LIMIT):
            run.send()
            await waiting.wait()
            run.writer.close()
            assert await run.finished.get() == 499
        assert run.upstreams["openai"].requests == 1 and run.upstreams["groq"].requests == 0
        assert not request_tasks()


@pytest.mark.parametrize("mode", ["error", "empty"])
async def test_stream_falls_back_over_http(mode: str) -> None:
    async with stack(mode) as run:
        async with asyncio.timeout(LIMIT):
            run.send()
            reply = await run.reader.read()
        assert reply.startswith(b"HTTP/1.1 200") and b"data: [DONE]" in reply
        assert b'"arguments":"{\\"a\\":"' in reply and reply.count(b"call_1") == 1
        assert run.upstreams["groq"].requests == 1


async def test_cut_after_the_first_chunk_sends_an_error_and_nothing_else() -> None:
    async with stack("one_then_cut") as run:
        async with asyncio.timeout(LIMIT):
            run.send()
            reply = await run.reader.read()
        assert reply.count(b"call_1") == 1 and b'"code":"provider_error"' in reply
        assert b"[DONE]" not in reply
        assert run.upstreams["openai"].requests == 1 and run.upstreams["groq"].requests == 0


async def test_total_failure_is_a_plain_http_error() -> None:
    async with stack("error", "error") as run:
        async with asyncio.timeout(LIMIT):
            run.send()
            reply = await run.reader.read()
        assert reply.startswith(b"HTTP/1.1 502") and b"text/event-stream" not in reply
        assert (run.upstreams["openai"].requests, run.upstreams["groq"].requests) == (2, 2)


async def test_tool_request_does_not_fall_back_to_an_undeclared_model() -> None:
    tools = [{"type": "function", "function": {"name": "f"}}]
    async with stack("error") as run:
        async with asyncio.timeout(LIMIT):
            run.send(tools=tools)
            reply = await run.reader.read()
        assert reply.startswith(b"HTTP/1.1 502") and run.upstreams["groq"].requests == 0
