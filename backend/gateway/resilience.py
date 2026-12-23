"""Error classification, retry policy and circuit breaker, used by gateway.execution.

Nothing here sleeps or does I/O: callers wait for the delays it returns, and clocks and
randomness are passed in so that tests are deterministic.
"""

import json
import math
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from enum import StrEnum
from types import TracebackType
from typing import Self

import httpx2
import openai

Clock = Callable[[], float]


class InvalidResponseError(Exception):
    """The provider answered with success, but not with a usable completion."""

    def __init__(self, response: object = None) -> None:
        super().__init__()
        self.response = response  # for its usage only; never logged or returned


class FailureKind(StrEnum):
    TIMEOUT = "timeout"
    CONNECTION = "connection"
    SERVER_ERROR = "server_error"
    INVALID_RESPONSE = "invalid_response"
    RATE_LIMITED = "rate_limited"
    MODEL_NOT_FOUND = "model_not_found"
    ENDPOINT_NOT_FOUND = "endpoint_not_found"
    PROVIDER_AUTH = "provider_auth"
    CLIENT_ERROR = "client_error"
    UNKNOWN = "unknown"


_RETRY_SAME_PROVIDER = frozenset(
    {FailureKind.CONNECTION, FailureKind.SERVER_ERROR, FailureKind.RATE_LIMITED}
)
_UNHEALTHY = frozenset(
    {
        FailureKind.TIMEOUT,
        FailureKind.CONNECTION,
        FailureKind.SERVER_ERROR,
        FailureKind.INVALID_RESPONSE,
    }
)
_FALLBACK = _UNHEALTHY | {FailureKind.RATE_LIMITED, FailureKind.MODEL_NOT_FOUND}


@dataclass(frozen=True)
class Failure:
    """What went wrong with one provider attempt. Holds no provider message."""

    kind: FailureKind
    retry_after: float | None = None  # seconds

    @property
    def may_fall_back(self) -> bool:
        return self.kind in _FALLBACK

    @property
    def counts_for_breaker(self) -> bool:
        return self.kind in _UNHEALTHY


def parse_retry_after(headers: httpx2.Headers, wall_clock: Clock = time.time) -> float | None:
    """Seconds to wait, from retry-after-ms or retry-after (seconds or an HTTP date)."""
    for name, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
        value = headers.get(name)
        if value is None:
            continue
        try:
            seconds = float(value) * scale
        except ValueError:
            if name != "retry-after":
                continue
            try:
                seconds = parsedate_to_datetime(value).timestamp() - wall_clock()
            except (TypeError, ValueError, OverflowError):
                return None
        return max(seconds, 0.0) if math.isfinite(seconds) else None
    return None


def _status_kind(error: openai.APIStatusError) -> FailureKind:
    status = error.status_code
    if status == 408:
        return FailureKind.TIMEOUT
    if status == 429:
        return FailureKind.RATE_LIMITED
    if status in (401, 403):
        return FailureKind.PROVIDER_AUTH
    if status == 404:
        # A wrong base URL or path has no model error code.
        if error.code == "model_not_found":
            return FailureKind.MODEL_NOT_FOUND
        return FailureKind.ENDPOINT_NOT_FOUND
    if status >= 500:
        return FailureKind.SERVER_ERROR
    if status >= 400:
        return FailureKind.CLIENT_ERROR
    return FailureKind.INVALID_RESPONSE


def classify(error: Exception, wall_clock: Clock = time.time) -> Failure:
    """Maps an exception from a provider call to a Failure. Cancellation is not a failure."""
    # Order matters: APITimeoutError is a subclass of APIConnectionError.
    if isinstance(error, (openai.APITimeoutError, httpx2.TimeoutException, TimeoutError)):
        return Failure(FailureKind.TIMEOUT)
    if isinstance(error, (openai.APIConnectionError, httpx2.TransportError, ConnectionError)):
        return Failure(FailureKind.CONNECTION)
    if isinstance(error, openai.APIStatusError):
        retry_after = parse_retry_after(error.response.headers, wall_clock)
        return Failure(_status_kind(error), retry_after)
    if isinstance(error, openai.APIError):
        # No status: an error event inside a stream, or a response that could not be read.
        if error.type == "invalid_request_error":
            return Failure(FailureKind.CLIENT_ERROR)
        return Failure(FailureKind.INVALID_RESPONSE)
    if isinstance(error, (json.JSONDecodeError, InvalidResponseError)):
        return Failure(FailureKind.INVALID_RESPONSE)
    return Failure(FailureKind.UNKNOWN)


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts_per_provider: int = 2
    max_total_attempts: int = 4
    base_delay: float = 0.25
    max_delay: float = 2.0
    max_retry_after: float = 5.0

    def __post_init__(self) -> None:
        if self.max_attempts_per_provider < 1 or self.max_total_attempts < 1:
            raise ValueError("attempt limits must be at least 1")
        if not 0 <= self.base_delay <= self.max_delay or self.max_retry_after < 0:
            raise ValueError("delays must satisfy 0 <= base_delay <= max_delay")

    def allows_attempt(self, provider_attempts: int, total_attempts: int) -> bool:
        """Whether one more attempt fits both limits, given the attempts already made."""
        return (
            provider_attempts < self.max_attempts_per_provider
            and total_attempts < self.max_total_attempts
        )

    def backoff(self, retry_number: int, rng: Callable[[], float] = random.random) -> float:
        """Exponential with equal jitter: between half of the step and the whole step."""
        step = min(self.max_delay, self.base_delay * 2.0 ** min(retry_number - 1, 30))
        return step / 2 + rng() * step / 2

    def retry_delay(
        self,
        failure: Failure,
        provider_attempts: int,
        total_attempts: int,
        time_left: float = math.inf,
        rng: Callable[[], float] = random.random,
    ) -> float | None:
        """Seconds to wait before retrying the same provider, or None not to retry it."""
        if failure.kind not in _RETRY_SAME_PROVIDER:
            return None
        if not self.allows_attempt(provider_attempts, total_attempts):
            return None
        if failure.retry_after is None:
            # A rate limit is retried only when the provider says how soon.
            if failure.kind is FailureKind.RATE_LIMITED:
                return None
            delay = self.backoff(provider_attempts, rng)
        elif failure.retry_after > self.max_retry_after:
            return None
        else:
            delay = max(failure.retry_after, self.backoff(provider_attempts, rng))
        return delay if delay < time_left else None


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True)
class BreakerConfig:
    failure_threshold: int = 5  # consecutive failures
    recovery_seconds: float = 30.0
    default_cooldown: float = 5.0  # for a 429 without Retry-After
    max_cooldown: float = 60.0

    def __post_init__(self) -> None:
        if self.failure_threshold < 1 or self.recovery_seconds <= 0:
            raise ValueError("failure_threshold >= 1 and recovery_seconds > 0 are required")
        if not 0 <= self.default_cooldown <= self.max_cooldown:
            raise ValueError("cooldowns must satisfy 0 <= default_cooldown <= max_cooldown")


class Permit:
    """Permission for one attempt. Settle it once; leaving a `with` block releases it."""

    def __init__(self, breaker: "CircuitBreaker", generation: int, probe: bool) -> None:
        self._breaker = breaker
        self._generation = generation
        self._settled = False
        self.probe = probe

    def succeeded(self) -> None:
        if self._settle():
            self._breaker._success(self._generation, self.probe)

    def failed(self, failure: Failure) -> None:
        if self._settle():
            self._breaker._failure(self._generation, self.probe, failure)

    def release(self) -> None:
        """No verdict on the provider, for example after cancellation."""
        if self._settle():
            self._breaker._release(self._generation, self.probe)

    def _settle(self) -> bool:
        first = not self._settled
        self._settled = True
        return first

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.release()


class CircuitBreaker:
    """One provider's breaker, in memory.

    For use from one event loop: no method awaits, so each transition is atomic there.
    It is not thread-safe, and separate processes do not share state.
    """

    def __init__(self, config: BreakerConfig | None = None, clock: Clock = time.monotonic) -> None:
        self.config = config or BreakerConfig()
        self._clock = clock
        self._state = CircuitState.CLOSED
        self._generation = 0  # changes with every transition, to ignore late results
        self._failures = 0
        self._opened_at = 0.0
        self._cooldown_until = 0.0
        self._probing = False

    @property
    def state(self) -> CircuitState:
        if (
            self._state is CircuitState.OPEN
            and self._clock() - self._opened_at >= self.config.recovery_seconds
        ):
            self._move_to(CircuitState.HALF_OPEN)
        return self._state

    def acquire(self) -> Permit | None:
        """None means: do not call this provider now."""
        state = self.state
        if state is CircuitState.OPEN or self._clock() < self._cooldown_until:
            return None
        probe = state is CircuitState.HALF_OPEN
        if probe:
            if self._probing:
                return None
            self._probing = True
        return Permit(self, self._generation, probe)

    def _move_to(self, state: CircuitState) -> None:
        self._state = state
        self._generation += 1
        self._failures = 0
        self._probing = False
        if state is CircuitState.OPEN:
            self._opened_at = self._clock()

    def _success(self, generation: int, probe: bool) -> None:
        if generation != self._generation:
            return
        if probe:
            self._move_to(CircuitState.CLOSED)
        else:
            self._failures = 0

    def _failure(self, generation: int, probe: bool, failure: Failure) -> None:
        if failure.kind is FailureKind.RATE_LIMITED:
            # Throttling is current information even from a late result.
            wait = failure.retry_after
            if wait is None:
                wait = self.config.default_cooldown
            until = self._clock() + min(wait, self.config.max_cooldown)
            self._cooldown_until = max(self._cooldown_until, until)
        if not failure.counts_for_breaker:
            self._release(generation, probe)
            return
        if generation != self._generation:
            return
        self._failures += 1
        if probe or self._failures >= self.config.failure_threshold:
            self._move_to(CircuitState.OPEN)

    def _release(self, generation: int, probe: bool) -> None:
        if probe and generation == self._generation:
            self._probing = False


class CircuitBreakers:
    """A separate breaker for each provider name."""

    def __init__(self, config: BreakerConfig | None = None, clock: Clock = time.monotonic) -> None:
        self._config = config
        self._clock = clock
        self._breakers: dict[str, CircuitBreaker] = {}

    def get(self, provider: str) -> CircuitBreaker:
        if provider not in self._breakers:
            self._breakers[provider] = CircuitBreaker(self._config, self._clock)
        return self._breakers[provider]
