"""Resilience foundations. A fake clock drives all timing: nothing here sleeps."""

import asyncio
import json
from email.utils import formatdate
from typing import Any

import httpx2
import openai
import pytest

from gateway.resilience import (
    BreakerConfig,
    CircuitBreaker,
    CircuitBreakers,
    CircuitState,
    Failure,
    FailureKind,
    Permit,
    RetryPolicy,
    classify,
    parse_retry_after,
)

REQUEST = httpx2.Request("POST", "https://provider.invalid/v1/chat/completions")
SERVER_ERROR = Failure(FailureKind.SERVER_ERROR)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def status_error(
    status: int, body: object | None = None, headers: dict[str, str] | None = None
) -> openai.APIStatusError:
    response = httpx2.Response(status, request=REQUEST, headers=headers)
    return openai.APIStatusError("boom", response=response, body=body)


def breaker(clock: FakeClock, **config: Any) -> CircuitBreaker:
    values: dict[str, Any] = {"failure_threshold": 3, "recovery_seconds": 30} | config
    return CircuitBreaker(BreakerConfig(**values), clock)


def permit(circuit: CircuitBreaker) -> Permit:
    granted = circuit.acquire()
    assert granted is not None
    return granted


def trip(circuit: CircuitBreaker) -> None:
    for _ in range(circuit.config.failure_threshold):
        permit(circuit).failed(SERVER_ERROR)


@pytest.mark.parametrize(
    "status,kind,fallback,counts",
    [
        (400, FailureKind.CLIENT_ERROR, False, False),
        (401, FailureKind.PROVIDER_AUTH, False, False),
        (403, FailureKind.PROVIDER_AUTH, False, False),
        (404, FailureKind.ENDPOINT_NOT_FOUND, False, False),
        (408, FailureKind.TIMEOUT, True, True),
        (422, FailureKind.CLIENT_ERROR, False, False),
        (429, FailureKind.RATE_LIMITED, True, False),
        (500, FailureKind.SERVER_ERROR, True, True),
        (502, FailureKind.SERVER_ERROR, True, True),
        (503, FailureKind.SERVER_ERROR, True, True),
        (529, FailureKind.SERVER_ERROR, True, True),
    ],
)
def test_status_classification(
    status: int, kind: FailureKind, fallback: bool, counts: bool
) -> None:
    failure = classify(status_error(status))
    assert failure.kind is kind
    assert (failure.may_fall_back, failure.counts_for_breaker) == (fallback, counts)


def test_missing_model_is_told_apart_from_a_wrong_endpoint() -> None:
    model = classify(status_error(404, {"code": "model_not_found"}))
    assert model.kind is FailureKind.MODEL_NOT_FOUND
    assert model.may_fall_back and not model.counts_for_breaker
    assert RetryPolicy().retry_delay(model, 1, 1) is None
    endpoint = classify(status_error(404, {"code": "unknown_url"}))
    assert endpoint.kind is FailureKind.ENDPOINT_NOT_FOUND


@pytest.mark.parametrize(
    "error,kind",
    [
        (openai.APITimeoutError(request=REQUEST), FailureKind.TIMEOUT),
        (httpx2.ReadTimeout("slow"), FailureKind.TIMEOUT),
        (TimeoutError(), FailureKind.TIMEOUT),
        (openai.APIConnectionError(request=REQUEST), FailureKind.CONNECTION),
        (httpx2.ConnectError("refused"), FailureKind.CONNECTION),
        (httpx2.RemoteProtocolError("cut off"), FailureKind.CONNECTION),
        (ConnectionResetError(), FailureKind.CONNECTION),
        (openai.APIError("x", REQUEST, body=None), FailureKind.INVALID_RESPONSE),
        (
            openai.APIError("x", REQUEST, body={"type": "invalid_request_error"}),
            FailureKind.CLIENT_ERROR,
        ),
        (json.JSONDecodeError("bad", "{", 1), FailureKind.INVALID_RESPONSE),
        (RuntimeError("a bug"), FailureKind.UNKNOWN),
    ],
)
def test_exception_classification(error: Exception, kind: FailureKind) -> None:
    assert classify(error).kind is kind


@pytest.mark.parametrize(
    "headers,expected",
    [
        ({}, None),
        ({"retry-after": "3"}, 3.0),
        ({"Retry-After": "-2"}, 0.0),
        ({"retry-after-ms": "1500", "retry-after": "9"}, 1.5),
        ({"retry-after-ms": "soon", "retry-after": "4"}, 4.0),
        ({"retry-after": formatdate(1010, usegmt=True)}, 10.0),
        ({"retry-after": formatdate(900, usegmt=True)}, 0.0),
        ({"retry-after": "soon"}, None),
        ({"retry-after": "inf"}, None),
        ({"retry-after": "nan"}, None),
    ],
)
def test_retry_after(headers: dict[str, str], expected: float | None) -> None:
    assert parse_retry_after(httpx2.Headers(headers), FakeClock()) == expected


def test_classification_reads_retry_after() -> None:
    assert classify(status_error(429, headers={"retry-after": "2"})).retry_after == 2.0


@pytest.mark.parametrize("kind", list(FailureKind))
def test_only_transient_failures_are_retried(kind: FailureKind) -> None:
    delay = RetryPolicy().retry_delay(Failure(kind, retry_after=1.0), 1, 1)
    retryable = {FailureKind.CONNECTION, FailureKind.SERVER_ERROR, FailureKind.RATE_LIMITED}
    assert (delay is not None) == (kind in retryable)


def test_attempt_limits() -> None:
    policy = RetryPolicy()
    assert policy.retry_delay(SERVER_ERROR, 1, 1) is not None
    assert policy.retry_delay(SERVER_ERROR, 2, 2) is None  # two for each provider
    assert policy.retry_delay(SERVER_ERROR, 1, 4) is None  # four in total
    assert policy.allows_attempt(0, 3) and not policy.allows_attempt(0, 4)


def test_rate_limit_retry_needs_a_short_retry_after() -> None:
    policy = RetryPolicy(max_retry_after=5)

    def delay(retry_after: float | None) -> float | None:
        return policy.retry_delay(Failure(FailureKind.RATE_LIMITED, retry_after), 1, 1)

    assert delay(None) is None
    assert delay(3) == 3
    assert delay(5) == 5
    assert delay(5.1) is None


def test_long_retry_after_also_stops_a_server_error_retry() -> None:
    failure = Failure(FailureKind.SERVER_ERROR, retry_after=60)
    assert RetryPolicy().retry_delay(failure, 1, 1) is None


def test_no_retry_that_would_pass_the_deadline() -> None:
    policy = RetryPolicy()
    assert policy.retry_delay(SERVER_ERROR, 1, 1, time_left=0.1, rng=lambda: 1.0) is None
    assert policy.retry_delay(SERVER_ERROR, 1, 1, time_left=1.0, rng=lambda: 1.0) == 0.25


@pytest.mark.parametrize("number,step", [(1, 0.25), (2, 0.5), (3, 1.0), (4, 2.0), (500, 2.0)])
def test_backoff_grows_is_capped_and_jittered(number: int, step: float) -> None:
    policy = RetryPolicy()
    assert policy.backoff(number, rng=lambda: 0.0) == step / 2
    assert policy.backoff(number, rng=lambda: 0.5) == step * 0.75
    assert policy.backoff(number, rng=lambda: 1.0) == step


@pytest.mark.parametrize(
    "values",
    [{"max_attempts_per_provider": 0}, {"max_total_attempts": 0}, {"base_delay": 3.0}],
)
def test_invalid_retry_policy(values: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(**values)


@pytest.mark.parametrize(
    "values",
    [{"failure_threshold": 0}, {"recovery_seconds": 0}, {"default_cooldown": 61}],
)
def test_invalid_breaker_config(values: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        BreakerConfig(**values)


def test_opens_at_the_threshold_of_consecutive_failures() -> None:
    circuit = breaker(FakeClock())
    permit(circuit).failed(SERVER_ERROR)
    permit(circuit).failed(SERVER_ERROR)
    permit(circuit).succeeded()  # resets the count
    permit(circuit).failed(SERVER_ERROR)
    permit(circuit).failed(SERVER_ERROR)
    assert circuit.state is CircuitState.CLOSED
    permit(circuit).failed(SERVER_ERROR)
    assert circuit.state is CircuitState.OPEN and circuit.acquire() is None


@pytest.mark.parametrize(
    "kind",
    [
        FailureKind.CLIENT_ERROR,
        FailureKind.PROVIDER_AUTH,
        FailureKind.MODEL_NOT_FOUND,
        FailureKind.ENDPOINT_NOT_FOUND,
        FailureKind.UNKNOWN,
    ],
)
def test_failures_that_say_nothing_about_health(kind: FailureKind) -> None:
    circuit = breaker(FakeClock())
    for _ in range(10):
        permit(circuit).failed(Failure(kind))
    assert circuit.state is CircuitState.CLOSED


def test_half_open_after_recovery_then_success_closes() -> None:
    clock = FakeClock()
    circuit = breaker(clock)
    trip(circuit)
    clock.now += 29.9
    assert circuit.acquire() is None
    clock.now += 0.1
    assert circuit.state is CircuitState.HALF_OPEN
    probe = permit(circuit)
    assert probe.probe and circuit.acquire() is None
    probe.succeeded()
    assert circuit.state is CircuitState.CLOSED and not permit(circuit).probe


def test_failed_probe_reopens_for_a_full_period() -> None:
    clock = FakeClock()
    circuit = breaker(clock)
    trip(circuit)
    clock.now += 30
    permit(circuit).failed(SERVER_ERROR)
    assert circuit.state is CircuitState.OPEN
    clock.now += 29
    assert circuit.acquire() is None
    clock.now += 1
    assert permit(circuit).probe


@pytest.mark.parametrize("retry_after,wait", [(None, 5.0), (12.0, 12.0), (3600.0, 60.0)])
def test_rate_limit_cools_down_without_opening(retry_after: float | None, wait: float) -> None:
    clock = FakeClock()
    circuit = breaker(clock, failure_threshold=1)
    permit(circuit).failed(Failure(FailureKind.RATE_LIMITED, retry_after))
    assert circuit.state is CircuitState.CLOSED and circuit.acquire() is None
    clock.now += wait - 0.1
    assert circuit.acquire() is None
    clock.now += 0.1
    assert circuit.acquire() is not None


def test_rate_limited_probe_frees_the_probe_slot_after_the_cooldown() -> None:
    clock = FakeClock()
    circuit = breaker(clock)
    trip(circuit)
    clock.now += 30
    permit(circuit).failed(Failure(FailureKind.RATE_LIMITED, 2))
    assert circuit.state is CircuitState.HALF_OPEN and circuit.acquire() is None
    clock.now += 2
    assert permit(circuit).probe


def test_client_error_on_a_probe_frees_the_slot() -> None:
    clock = FakeClock()
    circuit = breaker(clock)
    trip(circuit)
    clock.now += 30
    permit(circuit).failed(Failure(FailureKind.CLIENT_ERROR))
    assert circuit.state is CircuitState.HALF_OPEN and permit(circuit).probe


def test_late_results_from_an_earlier_state_are_ignored() -> None:
    clock = FakeClock()
    circuit = breaker(clock)
    late_success, late_failure = permit(circuit), permit(circuit)
    trip(circuit)
    late_success.succeeded()
    assert circuit.state is CircuitState.OPEN
    clock.now += 30
    probe = permit(circuit)
    late_failure.failed(SERVER_ERROR)
    assert circuit.state is CircuitState.HALF_OPEN and circuit.acquire() is None
    probe.succeeded()
    assert circuit.state is CircuitState.CLOSED


def test_a_permit_settles_only_once() -> None:
    circuit = breaker(FakeClock(), failure_threshold=2)
    granted = permit(circuit)
    granted.failed(SERVER_ERROR)
    granted.failed(SERVER_ERROR)
    granted.release()
    assert circuit.state is CircuitState.CLOSED


async def test_only_one_concurrent_caller_gets_the_probe() -> None:
    clock = FakeClock()
    circuit = breaker(clock)
    trip(circuit)
    clock.now += 30
    finish = asyncio.Event()
    asked = 0
    all_asked = asyncio.Event()

    async def call() -> bool:
        nonlocal asked
        granted = circuit.acquire()
        asked += 1
        if asked == 20:
            all_asked.set()
        if granted is None:
            return False
        with granted:
            await finish.wait()
            granted.succeeded()
        return True

    tasks = [asyncio.create_task(call()) for _ in range(20)]
    await all_asked.wait()
    finish.set()
    assert sum(await asyncio.gather(*tasks)) == 1
    assert circuit.state is CircuitState.CLOSED


async def test_cancelled_probe_releases_its_slot() -> None:
    clock = FakeClock()
    circuit = breaker(clock)
    trip(circuit)
    clock.now += 30
    started = asyncio.Event()

    async def call() -> None:
        with permit(circuit):
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(call())
    await started.wait()
    assert circuit.acquire() is None
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert circuit.state is CircuitState.HALF_OPEN and permit(circuit).probe


async def test_concurrent_failures_open_the_circuit_once() -> None:
    clock = FakeClock()
    circuit = breaker(clock)
    permits = [permit(circuit) for _ in range(10)]
    go = asyncio.Event()

    async def fail(granted: Permit, delay_opening: bool) -> None:
        await go.wait()
        if delay_opening:
            clock.now += 1  # a later failure must not restart the recovery period
        granted.failed(SERVER_ERROR)

    tasks = [asyncio.create_task(fail(p, i >= 3)) for i, p in enumerate(permits)]
    go.set()
    await asyncio.gather(*tasks)
    assert circuit.state is CircuitState.OPEN
    clock.now = 1030.0
    assert circuit.state is CircuitState.HALF_OPEN


def test_each_provider_has_its_own_breaker() -> None:
    circuits = CircuitBreakers(BreakerConfig(failure_threshold=1), FakeClock())
    permit(circuits.get("openai")).failed(SERVER_ERROR)
    assert circuits.get("openai").state is CircuitState.OPEN
    assert circuits.get("groq").state is CircuitState.CLOSED
