"""Retries, fallback, breakers and the deadline for non-streaming calls. No network."""

import asyncio
from typing import Any

import httpx2
import openai
import pytest

from gateway.errors import ApiError
from gateway.execution import ResilientExecutor
from gateway.providers import Provider
from gateway.resilience import BreakerConfig, CircuitBreakers, CircuitState

REQUEST = httpx2.Request("POST", "https://provider.invalid/v1/chat/completions")
ANSWER: Any = object()
HANG = "hang"


def status_error(status: int, headers: dict[str, str] | None = None) -> openai.APIStatusError:
    response = httpx2.Response(status, request=REQUEST, headers=headers)
    return openai.APIStatusError("boom", response=response, body=None)


class Scripted(Provider):
    """Plays its outcomes in order, then succeeds."""

    def __init__(self, name: str, *outcomes: object) -> None:
        super().__init__(name, None, [f"m-{name}"])  # type: ignore[arg-type]
        self.outcomes = list(outcomes)
        self.calls: list[str] = []
        self.started = asyncio.Event()

    async def complete(self, params: dict[str, Any], request_id: str) -> Any:
        self.calls.append(params["model"])
        self.started.set()
        outcome = self.outcomes.pop(0) if self.outcomes else ANSWER
        if outcome == HANG:
            await asyncio.Event().wait()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeTime:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def fake_executor(time: FakeTime, deadline: float = 30, threshold: int = 5) -> ResilientExecutor:
    return ResilientExecutor(
        10,
        deadline,
        breakers=CircuitBreakers(BreakerConfig(failure_threshold=threshold), time.clock),
        clock=time.clock,
        sleep=time.sleep,
        rng=lambda: 1.0,
    )


def real_executor(attempt_timeout: float, deadline: float) -> ResilientExecutor:
    breakers = CircuitBreakers(BreakerConfig(failure_threshold=1))
    return ResilientExecutor(attempt_timeout, deadline, breakers=breakers)


async def run(executor: ResilientExecutor, *providers: Scripted) -> Any:
    candidates: list[tuple[Provider, str]] = [(p, p.models[0]) for p in providers]
    return await executor.complete(candidates, {"messages": []}, "req-1")


async def test_server_error_is_retried_on_the_same_provider() -> None:
    time = FakeTime()
    first, second = Scripted("a", status_error(500)), Scripted("b")
    assert await run(fake_executor(time), first, second) is ANSWER
    assert (len(first.calls), len(second.calls)) == (2, 0)
    assert time.sleeps == [pytest.approx(0.27)]


async def test_falls_back_with_the_other_providers_model() -> None:
    first = Scripted("a", status_error(500), status_error(500))
    second = Scripted("b")
    assert await run(fake_executor(FakeTime()), first, second) is ANSWER
    assert first.calls == ["m-a", "m-a"] and second.calls == ["m-b"]


async def test_attempts_are_bounded_across_providers() -> None:
    providers = [Scripted(n, *[status_error(500)] * 3) for n in "abc"]
    with pytest.raises(ApiError) as caught:
        await run(fake_executor(FakeTime()), *providers)
    assert caught.value.status == 502
    assert [len(p.calls) for p in providers] == [2, 2, 0]


@pytest.mark.parametrize(
    "upstream,status", [(400, 400), (401, 502), (403, 502), (404, 502), (422, 400)]
)
async def test_some_failures_do_not_fall_back(upstream: int, status: int) -> None:
    first, second = Scripted("a", status_error(upstream)), Scripted("b")
    with pytest.raises(ApiError) as caught:
        await run(fake_executor(FakeTime()), first, second)
    assert caught.value.status == status
    assert (len(first.calls), len(second.calls)) == (1, 0)


async def test_short_retry_after_is_honoured() -> None:
    time = FakeTime()
    first = Scripted("a", status_error(429, {"retry-after": "2"}))
    assert await run(fake_executor(time), first) is ANSWER
    assert len(first.calls) == 2 and time.sleeps == [pytest.approx(2.02)]


async def test_rate_limited_provider_is_skipped_until_it_cools_down() -> None:
    time = FakeTime()
    executor = fake_executor(time)
    first, second = Scripted("a", status_error(429)), Scripted("b")
    await run(executor, first, second)
    await run(executor, first, second)
    assert (len(first.calls), len(second.calls)) == (1, 2)
    time.now += 5
    await run(executor, first, second)
    assert (len(first.calls), len(second.calls)) == (2, 2)


async def test_open_circuit_is_skipped_then_probed() -> None:
    time = FakeTime()
    executor = fake_executor(time, threshold=2)
    first, second = Scripted("a", status_error(500), status_error(500)), Scripted("b")
    await run(executor, first, second)
    await run(executor, first, second)
    assert (len(first.calls), len(second.calls)) == (2, 2)
    time.now += 30
    await run(executor, first, second)
    assert len(first.calls) == 3
    assert executor.breakers.get("a").state is CircuitState.CLOSED


async def test_every_circuit_open_is_unavailable() -> None:
    executor = fake_executor(FakeTime(), threshold=1)
    first = Scripted("a", status_error(500))
    with pytest.raises(ApiError):
        await run(executor, first)
    with pytest.raises(ApiError) as caught:
        await run(executor, first)
    assert (caught.value.status, caught.value.code) == (503, "provider_unavailable")
    assert len(first.calls) == 1


async def test_no_retry_wait_past_the_deadline() -> None:
    time = FakeTime()
    first, second = Scripted("a", status_error(500)), Scripted("b")
    assert await run(fake_executor(time, deadline=0.1), first, second) is ANSWER
    assert (len(first.calls), len(second.calls), time.sleeps) == (1, 1, [])


async def test_hung_provider_times_out_and_falls_back() -> None:
    first, second = Scripted("a", HANG), Scripted("b")
    assert await run(real_executor(0.05, 5), first, second) is ANSWER
    assert (len(first.calls), len(second.calls)) == (1, 1)


async def test_overall_deadline_stops_the_request() -> None:
    executor = real_executor(10, 0.1)
    first, second = Scripted("a", HANG), Scripted("b")
    with pytest.raises(ApiError) as caught:
        await run(executor, first, second)
    assert caught.value.status == 504 and not second.calls
    assert executor.breakers.get("a").state is CircuitState.OPEN


async def test_attempt_cut_short_by_the_deadline_is_not_blamed() -> None:
    executor = real_executor(0.2, 0.3)
    first, second = Scripted("a", HANG), Scripted("b", HANG)
    with pytest.raises(ApiError) as caught:
        await run(executor, first, second)
    assert caught.value.status == 504 and len(second.calls) == 1
    assert executor.breakers.get("a").state is CircuitState.OPEN
    assert executor.breakers.get("b").state is CircuitState.CLOSED


async def test_cancellation_stops_everything_without_blame() -> None:
    executor = real_executor(10, 10)
    first, second = Scripted("a", HANG), Scripted("b")
    task = asyncio.create_task(run(executor, first, second))
    await first.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not second.calls
    assert executor.breakers.get("a").state is CircuitState.CLOSED
