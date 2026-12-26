"""Atomic sliding-window rate limiting backed by Redis with endpoint-aware failure modes."""

import asyncio
import math
import time
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import structlog
from fastapi import Request
from redis.asyncio import Redis

from gateway.config import Settings
from gateway.db import KeyRecord
from gateway.errors import ApiError

FailurePolicy = Literal["closed", "degraded_local", "open"]

# Atomic sliding-window check-and-record in Redis sorted sets.
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local cutoff = now - window

redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
local count = redis.call('ZCARD', key)
if count >= limit then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  local retry_ms = window
  if #oldest >= 2 then
    retry_ms = math.max(1000, (tonumber(oldest[2]) + window) - now)
  end
  redis.call('PEXPIRE', key, window)
  return {0, 0, retry_ms}
end

redis.call('ZADD', key, now, member)
redis.call('PEXPIRE', key, window)
return {1, limit - count - 1, 0}
"""

_IS_BLOCKED_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local cutoff = now - window

redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
local count = redis.call('ZCARD', key)
if count >= limit then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  if #oldest >= 2 then
    return math.max(1000, (tonumber(oldest[2]) + window) - now)
  end
  return window
end
return 0
"""


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int
    mode: Literal["redis", "degraded_local", "fail_open"] = "redis"


class RateLimiter(Protocol):
    async def check(
        self,
        key: str,
        limit: int,
        window_seconds: int = 60,
        *,
        fail_policy: FailurePolicy | None = None,
    ) -> RateLimitResult: ...
    async def is_blocked(self, key: str, limit: int, window_seconds: int = 60) -> int: ...


class MemoryRateLimiter:
    """In-process sliding-window rate limiter for unit tests and Redis-degraded fallback."""

    def __init__(self, clock: Any = time.monotonic) -> None:
        self._clock = clock
        self._windows: dict[str, deque[float]] = {}

    async def is_blocked(self, key: str, limit: int, window_seconds: int = 60) -> int:
        now = float(self._clock())
        window = self._windows.get(key)
        if not window:
            return 0
        cutoff = now - window_seconds
        while window and window[0] <= cutoff:
            window.popleft()
        if not window:
            del self._windows[key]
            return 0
        if len(window) >= limit:
            return max(1, math.ceil((window[0] + window_seconds) - now))
        return 0

    async def check(
        self,
        key: str,
        limit: int,
        window_seconds: int = 60,
        *,
        fail_policy: FailurePolicy | None = None,
    ) -> RateLimitResult:
        del fail_policy
        now = float(self._clock())
        window = self._windows.setdefault(key, deque())
        cutoff = now - window_seconds
        while window and window[0] <= cutoff:
            window.popleft()
        if len(window) >= limit:
            retry_after = max(1, math.ceil((window[0] + window_seconds) - now))
            return RateLimitResult(False, limit, 0, retry_after, mode="degraded_local")
        window.append(now)
        return RateLimitResult(True, limit, limit - len(window), 0, mode="degraded_local")


class RedisRateLimiter:
    """Atomic sliding-window rate limiter using Redis sorted sets.

    When Redis is unavailable:
    - 'closed': returns HTTP 503.
    - 'degraded_local': enforces a tight per-process emergency cap so expensive/auth
      endpoints cannot become silently unrestricted.
    - 'open': allows low-risk traffic through.
    """

    def __init__(
        self,
        redis: Redis,
        timeout_seconds: float = 2.0,
        fail_mode: Literal["open", "closed"] = "open",
        degraded_cap: int = 20,
    ) -> None:
        self.redis = redis
        self.timeout_seconds = timeout_seconds
        self.fail_mode = fail_mode
        self.degraded_cap = degraded_cap
        self._emergency = MemoryRateLimiter()

    async def is_blocked(self, key: str, limit: int, window_seconds: int = 60) -> int:
        now_ms = int(time.time() * 1000)
        window_ms = window_seconds * 1000
        try:
            async with asyncio.timeout(self.timeout_seconds):
                retry_ms = int(
                    await self.redis.eval(
                        _IS_BLOCKED_LUA,
                        1,
                        f"tap:rl:{key}",
                        str(now_ms),
                        str(window_ms),
                        str(limit),
                    )
                )
            if retry_ms > 0:
                return max(1, math.ceil(retry_ms / 1000))
            return 0
        except Exception:
            if self.fail_mode == "closed":
                raise ApiError(
                    503, "rate_limiter_unavailable", "Rate limiting service is unavailable."
                ) from None
            return await self._emergency.is_blocked(f"em:{key}", limit, window_seconds)

    async def check(
        self,
        key: str,
        limit: int,
        window_seconds: int = 60,
        *,
        fail_policy: FailurePolicy | None = None,
    ) -> RateLimitResult:
        now_ms = int(time.time() * 1000)
        window_ms = window_seconds * 1000
        member = f"{now_ms}:{uuid.uuid4().hex[:12]}"
        try:
            async with asyncio.timeout(self.timeout_seconds):
                raw: Any = await self.redis.eval(
                    _SLIDING_WINDOW_LUA,
                    1,
                    f"tap:rl:{key}",
                    str(now_ms),
                    str(window_ms),
                    str(limit),
                    member,
                )
            allowed = bool(int(raw[0]))
            remaining = max(0, int(raw[1]))
            retry_ms = int(raw[2])
            retry_after = max(1, math.ceil(retry_ms / 1000)) if not allowed else 0
            return RateLimitResult(allowed, limit, remaining, retry_after, mode="redis")
        except Exception as error:
            effective: FailurePolicy = (
                "closed"
                if self.fail_mode == "closed" and fail_policy != "open"
                else (fail_policy or "degraded_local")
            )
            structlog.get_logger("gateway.ratelimit").warning(
                "rate_limit_redis_unavailable",
                error_type=type(error).__name__,
                effective_policy=effective,
            )
            if effective == "closed":
                raise ApiError(
                    503, "rate_limiter_unavailable", "Rate limiting service is unavailable."
                ) from None
            if effective == "degraded_local":
                capped = max(1, min(limit, self.degraded_cap))
                return await self._emergency.check(f"em:{key}", capped, window_seconds)
            return RateLimitResult(True, limit, limit, 0, mode="fail_open")


def _rate_limit_headers(limit: int, remaining: int, mode: str) -> dict[str, str]:
    headers = {
        "X-RateLimit-Limit": str(limit),
        "X-RateLimit-Remaining": str(remaining),
    }
    if mode != "redis":
        headers["X-RateLimit-Mode"] = mode
    return headers


def _raise_rate_limited(result: RateLimitResult) -> None:
    raise ApiError(
        429,
        "rate_limit_exceeded",
        f"Rate limit of {result.limit} requests per minute exceeded.",
        headers={
            "Retry-After": str(result.retry_after_seconds),
            "X-RateLimit-Limit": str(result.limit),
            "X-RateLimit-Remaining": "0",
            "X-RateLimit-Mode": result.mode,
        },
    )


async def enforce_rate_limit(
    request: Request,
    key: KeyRecord,
    *,
    scope: str = "gateway",
    fail_policy: FailurePolicy = "degraded_local",
) -> dict[str, str]:
    """Enforces team-wide and per-API-key RPM so creating keys cannot multiply team throughput."""
    settings: Settings = request.app.state.settings
    limit = key.rpm if key.rpm is not None else settings.default_rpm
    if limit is None:
        return {}
    limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return {}
    team_rl_key = f"team:{key.team_id}" if scope == "gateway" else f"{scope}:team:{key.team_id}"
    key_rl_key = f"key:{key.key_id}" if scope == "gateway" else f"{scope}:{key.key_id}"
    team_res = await limiter.check(team_rl_key, limit, window_seconds=60, fail_policy=fail_policy)
    if not team_res.allowed:
        _raise_rate_limited(team_res)
    key_res = await limiter.check(key_rl_key, limit, window_seconds=60, fail_policy=fail_policy)
    if not key_res.allowed:
        _raise_rate_limited(key_res)
    remaining = min(team_res.remaining, key_res.remaining)
    mode = key_res.mode if key_res.mode != "redis" else team_res.mode
    return _rate_limit_headers(limit, remaining, mode)


async def enforce_named_rate_limit(
    request: Request,
    bucket: str,
    limit: int,
    *,
    fail_policy: FailurePolicy = "degraded_local",
) -> dict[str, str]:
    """Enforces a named sliding-window RPM limit (e.g. MCP or key-creation endpoints)."""
    limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return {}
    result = await limiter.check(bucket, limit, window_seconds=60, fail_policy=fail_policy)
    if not result.allowed:
        _raise_rate_limited(result)
    return _rate_limit_headers(result.limit, result.remaining, result.mode)
