from __future__ import annotations

import asyncio
import secrets
import weakref

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from perichain.application.ports.identity import IPasswordHasher
from perichain.domain.identity.value_objects import HashedPassword


class Argon2idPasswordHasher(IPasswordHasher):
    """OWASP-recommended Argon2id configuration; no plaintext is ever retained.

    Argon2 is deliberately CPU and memory hard (~64 MiB each), so async callers must
    use ``ahash``/``averify``: they run in a worker thread (the event loop keeps
    serving other requests) behind a semaphore that bounds concurrent memory use.
    """

    def __init__(self, *, max_concurrency: int = 4) -> None:
        self._hasher = PasswordHasher(
            time_cost=3,
            memory_cost=65536,  # 64 MiB
            parallelism=2,
            hash_len=32,
            salt_len=16,
        )
        self._max_concurrency = max(1, max_concurrency)
        # One semaphore per running loop (tests create many loops; prod has one).
        self._semaphores: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Semaphore
        ] = weakref.WeakKeyDictionary()
        self._dummy: HashedPassword | None = None

    def hash(self, raw_password: str) -> HashedPassword:
        return HashedPassword(self._hasher.hash(raw_password))

    def verify(self, raw_password: str, hashed_password: HashedPassword) -> bool:
        try:
            return bool(self._hasher.verify(hashed_password.value, raw_password))
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def _semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        semaphore = self._semaphores.get(loop)
        if semaphore is None:
            semaphore = self._semaphores[loop] = asyncio.Semaphore(self._max_concurrency)
        return semaphore

    async def ahash(self, raw_password: str) -> HashedPassword:
        async with self._semaphore():
            return await asyncio.to_thread(self.hash, raw_password)

    async def averify(self, raw_password: str, hashed_password: HashedPassword) -> bool:
        async with self._semaphore():
            return await asyncio.to_thread(self.verify, raw_password, hashed_password)

    def needs_rehash(self, hashed_password: HashedPassword) -> bool:
        try:
            return bool(self._hasher.check_needs_rehash(hashed_password.value))
        except InvalidHashError:
            return True

    @property
    def dummy_hash(self) -> HashedPassword:
        # Random secret nobody knows; computed once, with the same parameters as real
        # digests so verifying against it costs the same as verifying a real account.
        if self._dummy is None:
            self._dummy = self.hash(secrets.token_urlsafe(24))
        return self._dummy
