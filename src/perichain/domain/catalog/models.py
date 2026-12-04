from __future__ import annotations

import math
import uuid
from dataclasses import dataclass

from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.common.value_objects import GeoCoordinates

# SRS FR-BRG-002 uses VERIFIED; the identity verification state machine uses
# KYC_VERIFIED. Both denote a profile cleared for marketplace discovery.
MATCHABLE_VERIFICATION_STATUSES: frozenset[str] = frozenset({"VERIFIED", "KYC_VERIFIED"})


@dataclass(frozen=True, slots=True)
class CounterpartyCandidate:
    """Public projection of a verified supplier, safe to return from matching.

    The owning ``tenant_id`` is retained for repository filtering and audit, but
    application DTOs deliberately do not expose it. No private identifiers,
    contact details or credentials are part of this projection.
    """

    profile_id: uuid.UUID
    tenant_id: uuid.UUID
    legal_name: str
    country: str
    coordinates: GeoCoordinates
    capability_vector: tuple[float, ...]
    verification_status: str
    product_category: str
    available_kg: float

    def __post_init__(self) -> None:
        if not self.legal_name.strip():
            raise InvariantViolationException(
                "Candidate legal name cannot be empty.",
                details=[{"field": "legal_name", "issue": "Legal name cannot be empty."}],
            )
        if len(self.country.strip().upper()) != 2:
            raise InvariantViolationException(
                "Candidate country must be a 2-letter code.",
                details=[{"field": "country", "issue": "Invalid country code."}],
            )
        if not self.capability_vector:
            raise InvariantViolationException(
                "Candidate capability vector cannot be empty.",
                details=[{"field": "capability_vector", "issue": "At least one dimension is required."}],
            )
        if not all(math.isfinite(value) for value in self.capability_vector):
            raise InvariantViolationException(
                "Candidate capability vector must contain finite numbers.",
                details=[{"field": "capability_vector", "issue": "Non-finite value detected."}],
            )
        if not math.isfinite(self.available_kg) or self.available_kg < 0:
            raise InvariantViolationException(
                "Available quantity cannot be negative or non-finite.",
                details=[{"field": "available_kg", "issue": "Invalid available quantity."}],
            )
        if not self.product_category.strip():
            raise InvariantViolationException(
                "Candidate product category cannot be empty.",
                details=[{"field": "product_category", "issue": "Category cannot be empty."}],
            )
