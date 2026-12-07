"""Port contract tests (Liskov): every adapter of a port must pass the same suite.

The in-memory twin is what unit tests rely on, so it must behave exactly like the
real adapter. Redis variants are marked ``integration`` and skip without Redis.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
import redis.asyncio as redis

from perichain.infrastructure.cache.cache import InMemoryCache, RedisCache
from perichain.infrastructure.cache.rate_limiter import InMemoryRateLimiter, RedisRateLimiter

REDIS_URL = "redis://localhost:6382/15"
ADAPTERS = ["memory", pytest.param("redis", marks=pytest.mark.integration)]


async def _require_redis() -> None:
    client = redis.from_url(REDIS_URL)
    try:
        await client.ping()
    except (redis.RedisError, OSError) as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"Redis is unavailable: {exc}")
    finally:
        await client.aclose()


@pytest.fixture(params=ADAPTERS)
async def cache(request):
    if request.param == "redis":
        await _require_redis()
        instance = RedisCache(REDIS_URL)
    else:
        instance = InMemoryCache()
    yield instance
    close = getattr(instance, "close", None)
    if close:
        await close()


@pytest.fixture(params=ADAPTERS)
async def limiter(request):
    if request.param == "redis":
        await _require_redis()
        instance = RedisRateLimiter(REDIS_URL, key_prefix=f"contract-{uuid.uuid4().hex[:8]}")
    else:
        instance = InMemoryRateLimiter()
    yield instance
    await instance.close()


def _key() -> str:
    return f"contract:{uuid.uuid4().hex}"


async def test_set_then_get_returns_value(cache):
    key = _key()
    await cache.set(key, "v", 30)
    assert await cache.get(key) == "v"


async def test_get_missing_returns_none(cache):
    assert await cache.get(_key()) is None


async def test_value_expires_after_ttl(cache):
    key = _key()
    await cache.set(key, "v", 1)
    await asyncio.sleep(1.3)
    assert await cache.get(key) is None


async def test_delete_removes_value(cache):
    key = _key()
    await cache.set(key, "v", 30)
    await cache.delete(key)
    assert await cache.get(key) is None


async def test_consume_returns_value_once(cache):
    key = _key()
    await cache.set(key, "once", 30)
    assert await cache.consume(key) == "once"
    assert await cache.consume(key) is None


async def test_add_if_absent_is_first_writer_wins(cache):
    key = _key()
    assert await cache.add_if_absent(key, "first", 30) is True
    assert await cache.add_if_absent(key, "second", 30) is False
    assert await cache.get(key) == "first"


async def test_concurrent_add_if_absent_has_exactly_one_winner(cache):
    key = _key()
    results = await asyncio.gather(*(cache.add_if_absent(key, str(i), 30) for i in range(20)))
    assert results.count(True) == 1


async def test_incr_with_ttl_counts_up(cache):
    key = _key()
    assert [await cache.incr_with_ttl(key, 30) for _ in range(3)] == [1, 2, 3]


async def test_limiter_allows_up_to_limit_then_denies(limiter):
    key = _key()
    decisions = [await limiter.acquire(key, limit=3, window_seconds=30) for _ in range(5)]
    assert [d.allowed for d in decisions] == [True, True, True, False, False]
    assert decisions[0].remaining == 2
    assert decisions[3].remaining == 0
    assert decisions[3].retry_after_seconds >= 1


async def test_limiter_keys_are_independent(limiter):
    a, b = _key(), _key()
    for _ in range(2):
        await limiter.acquire(a, limit=2, window_seconds=30)
    assert (await limiter.acquire(a, limit=2, window_seconds=30)).allowed is False
    assert (await limiter.acquire(b, limit=2, window_seconds=30)).allowed is True
