"""Phase 1a: equivalent spellings of one number collapse to one E.164 value (region IN)."""

from __future__ import annotations

import pytest

from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.identity.value_objects import PhoneNumber, normalize_phone

CANONICAL = "+919876543210"


@pytest.mark.parametrize(
    "raw",
    [
        "+919876543210",
        "919876543210",
        "09876543210",
        "9876543210",
        "+91 98765 43210",
        "+91-98765-43210",
        "(+91) 98765.43210",
        "0091 98765 43210",
        "  +919876543210  ",
    ],
)
def test_equivalent_indian_formats_collapse_to_one_value(raw: str) -> None:
    assert normalize_phone(raw) == CANONICAL
    assert PhoneNumber(raw) == PhoneNumber(CANONICAL)


def test_other_countries_need_their_plus_prefix() -> None:
    assert normalize_phone("+14155550123") == "+14155550123"
    assert normalize_phone("+44 20 7946 0958") == "+442079460958"
    assert normalize_phone("14155550123") is None  # bare 11 digits is not an IN number


@pytest.mark.parametrize("raw", ["", "abc", "+0123456789", "12345", "+91", "98765 4321x", "+" + "9" * 16])
def test_unreadable_numbers_are_rejected(raw: str) -> None:
    assert normalize_phone(raw) is None
    with pytest.raises(InvariantViolationException):
        PhoneNumber(raw)
