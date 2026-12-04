from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone

from perichain.application.ports.identity import ICacheService, IOTPChallengeStore
from perichain.domain.identity.otp import OTPChallenge


class InMemoryOTPChallengeStore(IOTPChallengeStore):
    def __init__(self) -> None:
        self._items: dict[uuid.UUID, OTPChallenge] = {}
        self._lock = asyncio.Lock()

    async def save(self, challenge: OTPChallenge) -> None:
        async with self._lock:
            self._items[challenge.id] = challenge

    async def get(self, challenge_id: uuid.UUID) -> OTPChallenge | None:
        async with self._lock:
            return self._items.get(challenge_id)

    async def try_consume(self, challenge_id: uuid.UUID) -> OTPChallenge | None:
        async with self._lock:
            return self._items.pop(challenge_id, None)

    async def delete(self, challenge_id: uuid.UUID) -> None:
        async with self._lock:
            self._items.pop(challenge_id, None)


class RedisOTPChallengeStore(IOTPChallengeStore):
    """TTL-backed OTP challenge store; payload is primitive JSON only."""

    def __init__(self, cache: ICacheService) -> None:
        self._cache = cache

    @staticmethod
    def _key(challenge_id: uuid.UUID) -> str:
        return f"otp:challenge:{challenge_id}"

    async def save(self, challenge: OTPChallenge) -> None:
        ttl = max(1, int((challenge.expires_at - datetime.now(timezone.utc)).total_seconds()) + 60)
        await self._cache.set(
            self._key(challenge.id),
            json.dumps(challenge.to_dict(), separators=(",", ":")),
            ttl,
        )

    async def get(self, challenge_id: uuid.UUID) -> OTPChallenge | None:
        raw = await self._cache.get(self._key(challenge_id))
        return self._deserialize(raw)

    async def try_consume(self, challenge_id: uuid.UUID) -> OTPChallenge | None:
        raw = await self._cache.consume(self._key(challenge_id))
        return self._deserialize(raw)

    async def delete(self, challenge_id: uuid.UUID) -> None:
        await self._cache.delete(self._key(challenge_id))

    @staticmethod
    def _deserialize(raw: str | None) -> OTPChallenge | None:
        if raw is None:
            return None
        try:
            return OTPChallenge.from_dict(json.loads(raw))
        except (ValueError, KeyError, TypeError):
            return None
