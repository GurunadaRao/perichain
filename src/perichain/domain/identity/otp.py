from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from perichain.domain.common.entity import BaseEntity


class OTPChannel(str, Enum):
    EMAIL = "EMAIL"
    PHONE = "PHONE"


@dataclass(kw_only=True)
class OTPChallenge(BaseEntity):
    """Time-boxed, attempt-limited verification challenge.

    Stores only a digest of the code. The plaintext exists only in the delivery
    adapter and is never persisted, logged, or returned by the API.
    """

    tenant_id: uuid.UUID
    user_id: uuid.UUID
    channel: OTPChannel
    destination: str
    hashed_code: str
    expires_at: datetime
    max_attempts: int = 5
    attempts: int = 0
    is_consumed: bool = False

    def is_expired(self, now: datetime | None = None) -> bool:
        return (now or datetime.now(timezone.utc)) >= self.expires_at

    @property
    def is_locked(self) -> bool:
        return self.attempts >= self.max_attempts

    def register_failure(self) -> int:
        """Records a failed attempt and returns the number of attempts remaining."""
        self.attempts += 1
        return max(0, self.max_attempts - self.attempts)

    def consume(self) -> None:
        self.is_consumed = True

    def is_usable(self, now: datetime | None = None) -> bool:
        return not self.is_consumed and not self.is_locked and not self.is_expired(now)

    def to_dict(self) -> dict[str, Any]:
        """Primitive-only representation for cache-backed persistence."""
        return {
            "id": str(self.id),
            "tenant_id": str(self.tenant_id),
            "user_id": str(self.user_id),
            "channel": self.channel.value,
            "destination": self.destination,
            "hashed_code": self.hashed_code,
            "expires_at": self.expires_at.isoformat(),
            "max_attempts": self.max_attempts,
            "attempts": self.attempts,
            "is_consumed": self.is_consumed,
            "created_at": self.created_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OTPChallenge":
        return cls(
            id=uuid.UUID(data["id"]),
            tenant_id=uuid.UUID(data["tenant_id"]),
            user_id=uuid.UUID(data["user_id"]),
            channel=OTPChannel(data["channel"]),
            destination=data["destination"],
            hashed_code=data["hashed_code"],
            expires_at=datetime.fromisoformat(data["expires_at"]),
            max_attempts=int(data["max_attempts"]),
            attempts=int(data["attempts"]),
            is_consumed=bool(data["is_consumed"]),
            created_at=datetime.fromisoformat(data["created_at"]),
        )
