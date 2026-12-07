from __future__ import annotations

import re
from dataclasses import dataclass, field

from perichain.domain.common.exceptions import InvariantViolationException

_EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")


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


def normalize_phone(raw: str, default_region_code: str = "91") -> str | None:
    """Collapses equivalent spellings of one number to E.164 (``+<digits>``).

    ``9876543210``, ``09876543210``, ``919876543210``, ``0091 98765-43210`` and
    ``+91 98765 43210`` all become ``+919876543210`` for the default region (India).
    Returns None when the input cannot be read as a phone number. The 0003 migration
    repeats these rules in SQL; keep the two in step.
    """
    cleaned = re.sub(r"[\s\-().]", "", raw.strip())
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    if cleaned.startswith("+"):
        digits = cleaned[1:]
    elif re.fullmatch(r"[0-9]+", cleaned):
        if len(cleaned) == 10:
            digits = default_region_code + cleaned
        elif len(cleaned) == 11 and cleaned.startswith("0"):
            digits = default_region_code + cleaned[1:]
        elif len(cleaned) == len(default_region_code) + 10 and cleaned.startswith(default_region_code):
            digits = cleaned
        else:
            return None
    else:
        return None
    if not re.fullmatch(r"[1-9][0-9]{6,14}", digits):
        return None
    return "+" + digits


@dataclass(frozen=True, slots=True)
class PhoneNumber:
    """E.164 phone number; equivalent spellings normalise to one value (default region IN)."""

    value: str

    def __post_init__(self) -> None:
        normalized = normalize_phone(self.value)
        if normalized is None:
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
