"""Provider calls: retries, fallback, circuit breakers and one overall deadline.

A streaming request is covered only up to its first chunk. From then on there is no retry,
fallback or overall deadline; the SDK's read timeout still applies.

Duplicate billing is possible. After a timeout or a connection failure, the provider may
already have done billable work, and the retry or fallback can be billed again.
"""

import asyncio
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Protocol, TypeVar

import anyio
import structlog
from openai import AsyncStream
from openai.types.chat import ChatCompletion, ChatCompletionChunk

from gateway.errors import ApiError
from gateway.providers import Provider, normalize_error
from gateway.resilience import (
    CircuitBreakers,
    CircuitState,
    Clock,
    Failure,
    FailureKind,
    InvalidResponseError,
    Permit,
    RetryPolicy,
    classify,
)

T = TypeVar("T")
Sleep = Callable[[float], Awaitable[None]]
# One attempt: provider, model and the seconds it may take.
Attempt = Callable[[Provider, str, float], Awaitable[T]]

# asyncio can wake a timer up to one clock tick early (about 16 ms on Windows).
_CLOCK_SLACK = 0.02


class AttemptHandle(Protocol):
    """What happened to one provider attempt, for the usage ledger."""

    def observe(self, response: object) -> None: ...
    async def succeeded(self, *, finalize_request: bool = True) -> None: ...
    async def failed(self, failure: Failure, *, output_started: bool = False) -> None: ...
    async def interrupted(self) -> None: ...
    async def not_sent(self) -> None: ...


class AttemptLog(Protocol):
    async def begin(self, provider: str, model: str, number: int) -> AttemptHandle: ...


async def _close_quietly(stream: AsyncStream[ChatCompletionChunk]) -> None:
    """Closes a provider stream, even while being cancelled, without raising."""
    with anyio.CancelScope(shield=True):
        try:
            await stream.close()
        except Exception as error:
            structlog.get_logger("gateway.execution").warning(
                "provider_stream_close_failed", error_type=type(error).__name__
            )


class PrimedStream:
    """A provider stream whose first chunk has arrived. Iterate it once, then close it.

    It owns the breaker permit of its attempt: a finished stream is a success, a failed one
    a failure, and one closed early gives no verdict.
    """

    def __init__(
        self,
        stream: AsyncStream[ChatCompletionChunk],
        iterator: AsyncIterator[ChatCompletionChunk],
        first: ChatCompletionChunk,
        permit: Permit,
        record: AttemptHandle | None = None,
    ) -> None:
        self._stream = stream
        self._iterator = iterator
        self._first = first
        self._permit = permit
        self._record = record
        self._completed = False
        self._failure: Failure | None = None
        if record is not None:
            record.observe(first)

    async def __aiter__(self) -> AsyncIterator[ChatCompletionChunk]:
        try:
            yield self._first
            async for chunk in self._iterator:
                if self._record is not None:
                    self._record.observe(chunk)
                yield chunk
        except Exception as error:
            self._failure = classify(error)
            self._permit.failed(self._failure)
            raise
        else:
            self._completed = True
            self._permit.succeeded()

    async def close(self) -> None:
        self._permit.release()
        try:
            await _close_quietly(self._stream)
        finally:
            # Recorded even if closing the stream was cancelled.
            await self._settle_record()

    async def _settle_record(self) -> None:
        if self._record is None:
            return
        if self._completed:
            await self._record.succeeded()
        elif self._failure is not None:
            await self._record.failed(self._failure, output_started=True)
        else:
            await self._record.interrupted()


class ResilientExecutor:
    """Tries each candidate in order. Breaker state lasts as long as this object."""

    def __init__(
        self,
        attempt_timeout: float,
        deadline: float,
        *,
        policy: RetryPolicy | None = None,
        breakers: CircuitBreakers | None = None,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self.attempt_timeout = attempt_timeout
        self.deadline = deadline
        self.policy = policy or RetryPolicy()
        self.breakers = breakers or CircuitBreakers(clock=clock)
        self._clock = clock
        self._sleep = sleep
        self._rng = rng

    async def complete(
        self,
        candidates: list[tuple[Provider, str]],
        params: dict[str, Any],
        request_id: str,
        record: AttemptLog | None = None,
        *,
        finalize_request: bool = True,
    ) -> ChatCompletion:
        """The first successful completion. Candidates are (provider, model), primary first."""

        async def attempt(provider: Provider, model: str, limit: float) -> ChatCompletion:
            async with asyncio.timeout(limit):
                return await provider.complete({**params, "model": model}, request_id)

        completion, permit, handle = await self._run(candidates, attempt, record)
        permit.succeeded()
        if handle is not None:
            handle.observe(completion)
            await handle.succeeded(finalize_request=finalize_request)
        return completion

    async def open_stream(
        self,
        candidates: list[tuple[Provider, str]],
        params: dict[str, Any],
        request_id: str,
        record: AttemptLog | None = None,
    ) -> PrimedStream:
        """The first stream that delivers a chunk. The caller must close it."""

        async def attempt(
            provider: Provider, model: str, limit: float
        ) -> tuple[
            AsyncStream[ChatCompletionChunk],
            AsyncIterator[ChatCompletionChunk],
            ChatCompletionChunk,
        ]:
            stream: AsyncStream[ChatCompletionChunk] | None = None
            try:
                async with asyncio.timeout(limit):
                    stream = await provider.stream({**params, "model": model}, request_id)
                    iterator = aiter(stream)
                    first = await anext(iterator, None)
                    if first is None:
                        raise InvalidResponseError
            except BaseException:
                if stream is not None:
                    await _close_quietly(stream)
                raise
            return stream, iterator, first

        (stream, iterator, first), permit, handle = await self._run(candidates, attempt, record)
        # A half-open breaker allows one probe, so a long stream must not hold it.
        if permit.probe:
            permit.succeeded()
        return PrimedStream(stream, iterator, first, permit, handle)

    async def _run(
        self,
        candidates: list[tuple[Provider, str]],
        attempt: Attempt[T],
        record: AttemptLog | None,
    ) -> tuple[T, Permit, AttemptHandle | None]:
        """The first successful attempt, with its permit still to be settled by the caller."""
        log = structlog.get_logger("gateway.execution")
        ends_at = self._clock() + self.deadline
        total = 0
        last_error: Exception | None = None
        for provider, model in candidates:
            circuit = self.breakers.get(provider.name)
            attempts = 0
            while self.policy.allows_attempt(attempts, total):
                time_left = ends_at - self._clock()
                if time_left <= _CLOCK_SLACK:
                    raise ApiError(504, "provider_timeout", "The provider did not respond in time.")
                permit = circuit.acquire()
                if permit is None:
                    log.warning("provider_skipped", provider=provider.name)
                    break
                handle: AttemptHandle | None = None
                if record is not None:
                    try:
                        handle = await record.begin(provider.name, model, total + 1)
                        # Recording takes time, so the attempt gets what is left now.
                        time_left = ends_at - self._clock()
                        if time_left <= _CLOCK_SLACK:
                            await handle.not_sent()
                            raise ApiError(
                                504, "provider_timeout", "The provider did not respond in time."
                            )
                    except BaseException:
                        permit.release()
                        raise
                attempts += 1
                total += 1
                try:
                    result = await attempt(provider, model, min(self.attempt_timeout, time_left))
                except Exception as error:
                    last_error = error
                    failure = classify(error)
                    if handle is not None and isinstance(error, InvalidResponseError):
                        handle.observe(error.response)  # keeps any reported usage
                    log.warning(
                        "provider_failed",
                        provider=provider.name,
                        error_type=type(error).__name__,
                        kind=failure.kind.value,
                        attempt=total,
                    )
                    # A later attempt cut short by the deadline did not get a fair
                    # chance, so it does not count against the provider.
                    if (
                        failure.kind is FailureKind.TIMEOUT
                        and total > 1
                        and time_left < self.attempt_timeout
                    ):
                        permit.release()
                    else:
                        permit.failed(failure)
                    if handle is not None:
                        await handle.failed(failure)
                except BaseException:
                    permit.release()  # cancellation says nothing about the provider
                    if handle is not None:
                        await handle.interrupted()
                    raise
                else:
                    log.info(
                        "provider_succeeded", provider=provider.name, model=model, attempts=total
                    )
                    return result, permit, handle
                if not failure.may_fall_back:
                    raise normalize_error(last_error) from None
                delay = self.policy.retry_delay(
                    failure,
                    attempts,
                    total,
                    time_left=ends_at - self._clock() - _CLOCK_SLACK,
                    rng=self._rng,
                )
                if delay is None or circuit.state is CircuitState.OPEN:
                    break
                await self._sleep(delay + _CLOCK_SLACK)
        if last_error is None:
            raise ApiError(503, "provider_unavailable", "No provider is available right now.")
        raise normalize_error(last_error) from None
