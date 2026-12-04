from __future__ import annotations

import asyncio
import time
from typing import Final

import redis.asyncio as redis

from perichain.application.ports.identity import ICacheService


class InMemoryCache(ICacheService):
    """Deterministic cache test double with TTL semantics; no external dependency."""

    def __init__(self) -> None:
        self._store: dict[str, tuple[str, float | None]] = {}
        self._lock: asyncio.Lock = asyncio.Lock()

    async def get(self, key: str) -> str | None:
        async with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            value, expires_at = entry
            if expires_at is not None and expires_at <= time.monotonic():
                del self._store[key]
                return None
            return value

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        async with self._lock:
            self._store[key] = (value, time.monotonic() + ttl_seconds)

    async def delete(self, key: str) -> None:
        async with self._lock:
            self._store.pop(key, None)

    async def consume(self, key: str) -> str | None:
        async with self._lock:
            entry = self._store.pop(key, None)
            if entry is None:
                return None
            value, expires_at = entry
            if expires_at is not None and expires_at <= time.monotonic():
                return None
            return value

    async def add_if_absent(self, key: str, value: str, ttl_seconds: int) -> bool:
        async with self._lock:
            entry = self._store.get(key)
            if entry is not None and (entry[1] is None or entry[1] > time.monotonic()):
                return False
            self._store[key] = (value, time.monotonic() + ttl_seconds)
            return True

    async def incr_with_ttl(self, key: str, ttl_seconds: int) -> int:
        async with self._lock:
            now = time.monotonic()
            entry = self._store.get(key)
            current = 0 if entry is None or entry[1] is None or entry[1] <= now else int(entry[0])
            updated = current + 1
            expiry = now + ttl_seconds if current == 0 else entry[1]
            self._store[key] = (str(updated), expiry)
            return updated

    async def ping(self) -> bool:
        return True


# Atomic INCR + EXPIRE-on-create. Redis executes the whole script as one command.
_INCR_WITH_TTL_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return current
"""


class RedisCache(ICacheService):
    """Redis-backed cache adapter implementing the minimal application port."""

    def __init__(self, url: str, *, key_prefix: str = "perichain") -> None:
        self._url: Final = url
        self._prefix: Final = key_prefix
        self._client = redis.from_url(url, decode_responses=True, socket_connect_timeout=2)

    def _key(self, key: str) -> str:
        return f"{self._prefix}:{key}"

    async def get(self, key: str) -> str | None:
        return await self._client.get(self._key(key))

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        await self._client.set(self._key(key), value, ex=max(1, ttl_seconds))

    async def delete(self, key: str) -> None:
        await self._client.delete(self._key(key))

    async def consume(self, key: str) -> str | None:
        # GETDEL is atomic in Redis 6.2+; no token/challenge can be consumed twice.
        return await self._client.getdel(self._key(key))

    async def add_if_absent(self, key: str, value: str, ttl_seconds: int) -> bool:
        return bool(await self._client.set(self._key(key), value, ex=max(1, ttl_seconds), nx=True))

    async def incr_with_ttl(self, key: str, ttl_seconds: int) -> int:
        return int(await self._client.eval(_INCR_WITH_TTL_LUA, 1, self._key(key), max(1, ttl_seconds)))

    async def ping(self) -> bool:
        try:
            return bool(await self._client.ping())
        except Exception:
            return False

    async def close(self) -> None:
        await self._client.aclose()
