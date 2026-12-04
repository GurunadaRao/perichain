from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from perichain.domain.identity.otp import OTPChannel, OTPChallenge
from perichain.infrastructure.cache.cache import InMemoryCache
from perichain.infrastructure.persistence.otp_challenge_store import InMemoryOTPChallengeStore


@pytest.mark.asyncio
async def test_cache_consume_is_single_use() -> None:
    cache = InMemoryCache()
    await cache.set("secret", "value", ttl_seconds=60)
    assert await cache.consume("secret") == "value"
    assert await cache.consume("secret") is None


@pytest.mark.asyncio
async def test_otp_challenge_can_only_be_claimed_once() -> None:
    store = InMemoryOTPChallengeStore()
    challenge = OTPChallenge(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        channel=OTPChannel.PHONE,
        destination="+919876543210",
        hashed_code="digest",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    await store.save(challenge)

    first, second = await asyncio.gather(
        store.try_consume(challenge.id), store.try_consume(challenge.id)
    )
    assert sum(item is not None for item in (first, second)) == 1
