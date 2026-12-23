"""Atomic sliding-window rate limiting backed by Redis (with safe failure handling)."""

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

# Atomic sliding-window check-and-record in Redis sorted sets.
# KEYS[1] = sorted set key
# ARGV[1] = current timestamp in ms
# ARGV[2] = window size in ms
# ARGV[3] = limit (requests per window)
# ARGV[4] = unique member id
# Returns {allowed (1|0), remaining, retry_after_ms}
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


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int


class RateLimiter(Protocol):
    async def check(self, key: str, limit: int, window_seconds: int = 60) -> RateLimitResult: ...


class RedisRateLimiter:
    """Atomic sliding-window rate limiter using Redis sorted sets."""

    def __init__(
        self,
        redis: Redis,
        timeout_seconds: float = 2.0,
        fail_mode: Literal["open", "closed"] = "open",
    ) -> None:
        self.redis = redis
        self.timeout_seconds = timeout_seconds
        self.fail_mode = fail_mode

    async def check(self, key: str, limit: int, window_seconds: int = 60) -> RateLimitResult:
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
            return RateLimitResult(allowed, limit, remaining, retry_after)
        except Exception as error:
            structlog.get_logger("gateway.ratelimit").warning(
                "rate_limit_redis_unavailable",
                error_type=type(error).__name__,
                fail_mode=self.fail_mode,
            )
            if self.fail_mode == "closed":
                raise ApiError(
                    503, "rate_limiter_unavailable", "Rate limiting service is unavailable."
                ) from None
            return RateLimitResult(True, limit, limit, 0)


class MemoryRateLimiter:
    """In-process sliding-window rate limiter for unit tests."""

    def __init__(self, clock: Any = time.monotonic) -> None:
        self._clock = clock
        self._windows: dict[str, deque[float]] = {}

    async def check(self, key: str, limit: int, window_seconds: int = 60) -> RateLimitResult:
        now = float(self._clock())
        window = self._windows.setdefault(key, deque())
        cutoff = now - window_seconds
        while window and window[0] <= cutoff:
            window.popleft()
        if len(window) >= limit:
            retry_after = max(1, math.ceil((window[0] + window_seconds) - now))
            return RateLimitResult(False, limit, 0, retry_after)
        window.append(now)
        return RateLimitResult(True, limit, limit - len(window), 0)


async def enforce_rate_limit(request: Request, key: KeyRecord) -> dict[str, str]:
    """Enforces per-API-key RPM if configured on the team or globally. Returns response headers."""
    settings: Settings = request.app.state.settings
    limit = key.rpm if key.rpm is not None else settings.default_rpm
    if limit is None:
        return {}
    limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return {}
    result = await limiter.check(f"key:{key.key_id}", limit, window_seconds=60)
    if not result.allowed:
        raise ApiError(
            429,
            "rate_limit_exceeded",
            f"Rate limit of {limit} requests per minute exceeded.",
            headers={
                "Retry-After": str(result.retry_after_seconds),
                "X-RateLimit-Limit": str(result.limit),
                "X-RateLimit-Remaining": "0",
            },
        )
    return {
        "X-RateLimit-Limit": str(result.limit),
        "X-RateLimit-Remaining": str(result.remaining),
    }
