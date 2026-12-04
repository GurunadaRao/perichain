from __future__ import annotations

import re
from dataclasses import dataclass, field

from perichain.domain.common.exceptions import InvariantViolationException

_EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
_PHONE_PATTERN = re.compile(r"^\+?[0-9]{7,15}$")


@dataclass(frozen=True, slots=True)
class EmailAddress:
    """Normalized, validated email identity value object."""

    value: str

    def __post_init__(self) -> None:
        normalized = self.value.strip().lower()
        if len(normalized) > 254 or not _EMAIL_PATTERN.fullmatch(normalized):
            raise InvariantViolationException(
                "A valid email address is required.",
                details=[{"field": "email", "issue": "Invalid email format."}],
            )
        object.__setattr__(self, "value", normalized)

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True)
class PhoneNumber:
    """E.164-style phone number with lenient input normalization."""

    value: str

    def __post_init__(self) -> None:
        normalized = re.sub(r"[\s\-()]", "", self.value.strip())
        if not _PHONE_PATTERN.fullmatch(normalized):
            raise InvariantViolationException(
                "A valid phone number is required.",
                details=[{"field": "phone_number", "issue": "Invalid phone number format."}],
            )
        object.__setattr__(self, "value", normalized)

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True)
class HashedPassword:
    """Opaque password digest. Its repr/str are masked to prevent accidental logging."""

    _value: str = field(repr=False)

    def __post_init__(self) -> None:
        if not self._value or len(self._value) < 10 or any(ch.isspace() for ch in self._value):
            raise InvariantViolationException("Invalid password digest.")
        if self._value.startswith("plaintext:"):
            raise InvariantViolationException("Password digest cannot be plaintext.")

    @property
    def value(self) -> str:
        """Explicit accessor for persistence only — never log or serialize to clients."""
        return self._value

    def __str__(self) -> str:
        return "HashedPassword(***)"

    def __repr__(self) -> str:
        return "HashedPassword(***)"
