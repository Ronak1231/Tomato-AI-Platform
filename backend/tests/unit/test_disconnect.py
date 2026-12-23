"""Non-streaming client disconnects. Loopback sockets only: no network, no real keys."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import openai
import pytest
import uvicorn
from openai import AsyncOpenAI

from gateway.auth import generate_key, hash_key
from gateway.config import Settings
from gateway.db import KeyRecord
from gateway.disconnect import ClientDisconnected, run_until_disconnect
from gateway.errors import ApiError
from gateway.execution import ResilientExecutor
from gateway.main import create_app
from gateway.providers import Provider, ProviderRegistry
from gateway.resilience import BreakerConfig, CircuitBreakers, CircuitState

PEPPER = "unit-test-pepper-" + "x" * 32
LIMIT = 5  # seconds: only stops a broken test from hanging
ANSWER: Any = object()
HANG = "hang"


class Caller:
    """The receive channel of a request whose body has already been read."""

    def __init__(self) -> None:
        self.gone = asyncio.Event()
        self.stopped_listening = False

    async def receive(self) -> Any:
        try:
            await self.gone.wait()
        except asyncio.CancelledError:
            self.stopped_listening = True
            raise
        return {"type": "http.disconnect"}


class Scripted(Provider):
    def __init__(self, name: str, *outcomes: object) -> None:
        super().__init__(name, None, [f"m-{name}"])  # type: ignore[arg-type]
        self.outcomes = list(outcomes)
        self.calls = 0
        self.started = asyncio.Event()
        self.cancelled = False

    async def complete(self, params: dict[str, Any], request_id: str) -> Any:
        self.calls += 1
        self.started.set()
        outcome = self.outcomes.pop(0) if self.outcomes else ANSWER
        if outcome == HANG:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def execute(executor: ResilientExecutor, caller: Caller, *providers: Scripted) -> Any:
    candidates: list[tuple[Provider, str]] = [(p, p.models[0]) for p in providers]
    return run_until_disconnect(
        caller.receive, lambda: executor.complete(candidates, {"messages": []}, "req-1")
    )


def connection_error() -> openai.APIConnectionError:
    return openai.APIConnectionError(request=httpx2.Request("POST", "https://provider.invalid"))


async def no_wait(_: float) -> None:
    return None


def assert_no_leaked_tasks() -> None:
    assert asyncio.all_tasks() == {asyncio.current_task()}


async def test_disconnect_cancels_the_active_call_and_nothing_follows() -> None:
    caller, first, second = Caller(), Scripted("a", HANG), Scripted("b")
    executor = ResilientExecutor(60, 90)
    request = asyncio.create_task(execute(executor, caller, first, second))
    async with asyncio.timeout(LIMIT):
        await first.started.wait()
        caller.gone.set()
        with pytest.raises(ClientDisconnected):
            await request
    assert first.cancelled and (first.calls, second.calls) == (1, 0)
    assert executor.breakers.get("a").state is CircuitState.CLOSED
    assert_no_leaked_tasks()


async def test_disconnect_during_a_retry_wait_stops_the_retry() -> None:
    waiting = asyncio.Event()

    async def sleep(_: float) -> None:
        waiting.set()
        await asyncio.Event().wait()

    caller, first, second = Caller(), Scripted("a", connection_error()), Scripted("b")
    executor = ResilientExecutor(60, 90, sleep=sleep)
    request = asyncio.create_task(execute(executor, caller, first, second))
    async with asyncio.timeout(LIMIT):
        await waiting.wait()
        caller.gone.set()
        with pytest.raises(ClientDisconnected):
            await request
    assert (first.calls, second.calls) == (1, 0)
    assert_no_leaked_tasks()


async def test_disconnect_releases_a_half_open_probe() -> None:
    now = 1000.0
    breakers = CircuitBreakers(BreakerConfig(failure_threshold=1), lambda: now)
    executor = ResilientExecutor(60, 90, breakers=breakers, clock=lambda: now)
    with pytest.raises(ApiError):
        await execute(executor, Caller(), Scripted("a", connection_error(), connection_error()))
    assert breakers.get("a").state is CircuitState.OPEN
    now += 30
    caller, probe = Caller(), Scripted("a", HANG)
    request = asyncio.create_task(execute(executor, caller, probe))
    async with asyncio.timeout(LIMIT):
        await probe.started.wait()
        assert breakers.get("a").acquire() is None  # the probe is taken
        caller.gone.set()
        with pytest.raises(ClientDisconnected):
            await request
    assert breakers.get("a").state is CircuitState.HALF_OPEN
    assert await execute(executor, Caller(), Scripted("a")) is ANSWER
    assert breakers.get("a").state is CircuitState.CLOSED


async def test_caller_already_gone_starts_no_provider_call() -> None:
    caller, provider = Caller(), Scripted("a")
    caller.gone.set()
    with pytest.raises(ClientDisconnected):
        await execute(ResilientExecutor(60, 90), caller, provider)
    assert provider.calls == 0
    assert_no_leaked_tasks()


async def test_success_stops_the_watcher() -> None:
    caller = Caller()
    assert await execute(ResilientExecutor(60, 90), caller, Scripted("a")) is ANSWER
    assert caller.stopped_listening
    assert_no_leaked_tasks()


async def test_provider_errors_keep_their_retries_fallback_and_error() -> None:
    caller = Caller()
    first = Scripted("a", connection_error(), connection_error())
    second = Scripted("b", connection_error(), connection_error())
    with pytest.raises(ApiError) as caught:
        await execute(ResilientExecutor(60, 90, sleep=no_wait), caller, first, second)
    assert caught.value.status == 502 and (first.calls, second.calls) == (2, 2)
    assert caller.stopped_listening
    assert_no_leaked_tasks()


async def test_cancelling_the_request_task_leaves_no_tasks() -> None:
    caller, provider = Caller(), Scripted("a", HANG)
    request = asyncio.create_task(execute(ResilientExecutor(60, 90), caller, provider))
    async with asyncio.timeout(LIMIT):
        await provider.started.wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
    assert provider.cancelled and caller.stopped_listening
    assert_no_leaked_tasks()


# End to end: a real Uvicorn server and the real SDK, against a fake provider on loopback.


class Upstream:
    def __init__(self, status: int | None) -> None:
        self.status = status  # None: never answers
        self.requests = 0
        self.received = asyncio.Event()
        self.closed = asyncio.Event()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                await read_message(reader)
                self.requests += 1
                self.received.set()
                if self.status is None:
                    await reader.read()  # returns when the gateway closes the connection
                    return
                body = {
                    "id": "c",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "m",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": "hi"},
                        }
                    ],
                }
                data = json.dumps(body).encode()
                writer.write(
                    f"HTTP/1.1 {self.status} X\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {len(data)}\r\n\r\n".encode()
                    + data
                )
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.closed.set()
            writer.close()


async def read_message(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    head = await reader.readuntil(b"\r\n\r\n")
    lines = head.decode().lower().split("\r\n")
    length = next(int(x.split(":")[1]) for x in lines if x.startswith("content-length:"))
    status = int(lines[0].split()[1]) if lines[0].startswith("http/") else 0
    return status, await reader.readexactly(length)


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


@asynccontextmanager
async def stack(openai_status: int | None) -> AsyncIterator[Any]:
    upstreams = {"openai": Upstream(openai_status), "groq": Upstream(200)}
    listeners = []
    registry = ProviderRegistry()
    for name, upstream in upstreams.items():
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
    finished: asyncio.Queue[int] = asyncio.Queue()

    async def observed(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        status = 0

        async def capture(message: Any) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        await app(scope, receive, capture)
        finished.put_nowait(status)

    server = Server(uvicorn.Config(observed, host="127.0.0.1", port=0, log_config=None))
    serving = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(LIMIT):
            await server.ready.wait()
        store = Store()
        app.state.store = store
        app.state.providers = registry
        port = server.servers[0].sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        body = json.dumps({"model": "m-openai", "messages": [{"role": "user", "content": "x"}]})
        request = (
            f"POST /v1/chat/completions HTTP/1.1\r\nHost: test\r\n"
            f"Authorization: Bearer {store.key}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n\r\n{body}"
        ).encode()
        yield app, upstreams, reader, writer, request, finished
        writer.close()
    finally:
        server.should_exit = True
        await serving
        await registry.aclose()
        for listener in listeners:
            listener.close()


async def test_http_disconnect_closes_the_provider_connection() -> None:
    async with stack(None) as (app, upstreams, _, writer, request, finished):
        async with asyncio.timeout(LIMIT):
            writer.write(request)
            await upstreams["openai"].received.wait()
            writer.close()
            await upstreams["openai"].closed.wait()
            assert await finished.get() == 499
        assert upstreams["openai"].requests == 1 and upstreams["groq"].requests == 0
        assert app.state.executor.breakers.get("openai").state is CircuitState.CLOSED
        names = {t.get_coro().__qualname__ for t in asyncio.all_tasks()}
        assert not names & {"_wait_for_disconnect", "ResilientExecutor.complete"}


@pytest.mark.parametrize("upstream_status", [200, 400])
async def test_connected_caller_gets_the_answer_on_a_reused_connection(
    upstream_status: int,
) -> None:
    async with stack(upstream_status) as (_, upstreams, reader, writer, request, finished):
        async with asyncio.timeout(LIMIT):
            for _attempt in range(2):
                writer.write(request)
                status, _body = await read_message(reader)
                assert status == upstream_status and await finished.get() == upstream_status
        assert upstreams["openai"].requests == 2 and upstreams["groq"].requests == 0
