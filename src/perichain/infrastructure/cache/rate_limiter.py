from __future__ import annotations

import asyncio
import math
import time
import uuid
from collections import deque
from typing import Final

import redis.asyncio as redis

from perichain.application.ports.rate_limiting import IRateLimiter, RateLimitDecision

# Sliding-window log. Scores are request timestamps in milliseconds; a unique
# member prevents collisions for concurrent requests in the same millisecond.
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
redis.call('ZREMRANGEBYSCORE', key, 0, now - window)
local count = redis.call('ZCARD', key)
if count < limit then
    redis.call('ZADD', key, now, member)
    redis.call('EXPIRE', key, math.ceil(window / 1000))
    return {1, limit - count - 1, 0, math.floor((now + window) / 1000)}
end
local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
local oldest_at = tonumber(oldest[2])
local retry_ms = window - (now - oldest_at)
if retry_ms < 1 then retry_ms = 1 end
return {0, 0, math.ceil(retry_ms / 1000), math.floor((oldest_at + window) / 1000)}
"""


class InMemoryRateLimiter(IRateLimiter):
    """Deterministic sliding-window limiter for dependency-free tests."""

    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    async def acquire(self, key: str, *, limit: int, window_seconds: int) -> RateLimitDecision:
        now = time.monotonic()
        cutoff = now - window_seconds
        async with self._lock:
            events = self._events.setdefault(key, deque())
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) < limit:
                events.append(now)
                return RateLimitDecision(
                    allowed=True,
                    limit=limit,
                    remaining=limit - len(events),
                    retry_after_seconds=0,
                    reset_at_epoch=int(time.time() + window_seconds),
                )
            retry = max(1, math.ceil(events[0] + window_seconds - now))
            return RateLimitDecision(
                allowed=False,
                limit=limit,
                remaining=0,
                retry_after_seconds=retry,
                reset_at_epoch=int(time.time() + retry),
            )

    async def close(self) -> None:
        return None


class RedisRateLimiter(IRateLimiter):
    """Redis-backed sliding-window limiter; evaluation is atomic via Lua."""

    def __init__(self, url: str, *, key_prefix: str = "perichain") -> None:
        self._url: Final = url
        self._prefix: Final = key_prefix
        self._client = redis.from_url(url, decode_responses=True, socket_connect_timeout=2)

    async def acquire(self, key: str, *, limit: int, window_seconds: int) -> RateLimitDecision:
        now_ms = int(time.time() * 1000)
        window_ms = max(1, window_seconds) * 1000
        allowed, remaining, retry_after, reset_at = await self._client.eval(
            _SLIDING_WINDOW_LUA,
            1,
            f"{self._prefix}:ratelimit:{key}",
            now_ms,
            window_ms,
            max(1, limit),
            uuid.uuid4().hex,
        )
        return RateLimitDecision(
            allowed=bool(allowed),
            limit=limit,
            remaining=int(remaining),
            retry_after_seconds=int(retry_after),
            reset_at_epoch=int(reset_at),
        )

    async def close(self) -> None:
        await self._client.aclose()
