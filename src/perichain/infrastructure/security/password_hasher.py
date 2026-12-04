from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from perichain.application.ports.identity import IPasswordHasher
from perichain.domain.identity.value_objects import HashedPassword


class Argon2idPasswordHasher(IPasswordHasher):
    """OWASP-recommended Argon2id configuration; no plaintext is ever retained."""

    def __init__(self) -> None:
        self._hasher = PasswordHasher(
            time_cost=3,
            memory_cost=65536,  # 64 MiB
            parallelism=2,
            hash_len=32,
            salt_len=16,
        )

    def hash(self, raw_password: str) -> HashedPassword:
        return HashedPassword(self._hasher.hash(raw_password))

    def verify(self, raw_password: str, hashed_password: HashedPassword) -> bool:
        try:
            return bool(self._hasher.verify(hashed_password.value, raw_password))
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False
