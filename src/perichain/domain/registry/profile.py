from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum

from perichain.domain.common.entity import BaseEntity
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.identity.models import UserRole

# Format only: 15 characters, GSTIN layout. No government lookup (out of scope).
_GSTIN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_PIN = re.compile(r"^[1-9][0-9]{5}$")


class ProfileStatus(str, Enum):
    DRAFT = "DRAFT"
    VERIFIED = "VERIFIED"
    SUSPENDED = "SUSPENDED"


def _problem(field: str, issue: str) -> InvariantViolationException:
    return InvariantViolationException(
        "The business details are not valid.", details=[{"field": field, "issue": issue}]
    )


@dataclass(kw_only=True)
class BusinessProfile(BaseEntity):
    """A tenant's private business details and evidence. Other tenants never read this;
    they see only the public ``match_candidates`` projection (Phase 2)."""

    tenant_id: uuid.UUID
    role: UserRole
    legal_name: str
    gstin: str | None = None  # manufacturer, distributor, retailer, logistics
    land_identifier: str | None = None  # farmer: land record or FPO registration
    address_line: str
    pin_code: str
    state: str
    country: str = "IN"
    status: ProfileStatus = ProfileStatus.DRAFT
    geocode_status: str = "PENDING"  # PENDING | OK | FAILED
    latitude: float | None = None
    longitude: float | None = None

    def __post_init__(self) -> None:
        self.legal_name = self.legal_name.strip()
        self.address_line = self.address_line.strip()
        self.state = self.state.strip()
        self.country = self.country.strip().upper()
        if not self.legal_name:
            raise _problem("legal_name", "Legal name is required.")
        if not self.address_line or not self.state:
            raise _problem("address", "Address and state are required.")
        if not _PIN.fullmatch(self.pin_code):
            raise _problem("pin_code", "A 6-digit PIN code is required.")
        if len(self.country) != 2:
            raise _problem("country", "Use a 2-letter country code.")
        if self.role is UserRole.FARMER:
            self.land_identifier = (self.land_identifier or "").strip() or None
            if self.land_identifier is None or len(self.land_identifier) > 64:
                raise _problem("land_identifier", "Land or FPO identifier is required.")
            self.gstin = None
        else:
            self.gstin = (self.gstin or "").strip().upper() or None
            if self.gstin is None or not _GSTIN.fullmatch(self.gstin):
                raise _problem("gstin", "A valid 15-character GSTIN is required.")
            self.land_identifier = None

    def set_location(self, latitude: float | None, longitude: float | None) -> None:
        """Records a geocode result. ``None`` marks it FAILED: verified but not searchable."""
        ok = latitude is not None and longitude is not None
        self.latitude, self.longitude = (latitude, longitude) if ok else (None, None)
        self.geocode_status = "OK" if ok else "FAILED"
        self.updated_at = datetime.now(UTC)

    @property
    def searchable(self) -> bool:
        return self.status is ProfileStatus.VERIFIED and self.geocode_status == "OK"

    def verify(self) -> None:
        self.status = ProfileStatus.VERIFIED
        self.updated_at = datetime.now(UTC)

    def suspend(self) -> None:
        self._move(ProfileStatus.VERIFIED, ProfileStatus.SUSPENDED)

    def reinstate(self) -> None:
        self._move(ProfileStatus.SUSPENDED, ProfileStatus.VERIFIED)

    def _move(self, expected: ProfileStatus, new: ProfileStatus) -> None:
        if self.status is not expected:
            raise InvariantViolationException(
                f"Business must be {expected.value} (current status: {self.status.value})."
            )
        self.status = new
        self.updated_at = datetime.now(UTC)
