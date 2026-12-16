from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from perichain.domain.catalog.matching import PRODUCT_CATEGORIES
from perichain.domain.common.entity import BaseEntity
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.common.value_objects import GeoCoordinates, Money, TemperatureRange


@dataclass(frozen=True)
class ContractTerms:
    """Immutable terms of a digital supply contract.

    All commercial invariants are enforced here — the aggregate, application layer
    and API never need to re-check price, quantity, temperature or window validity.
    """

    commodity_name: str
    quantity_kg: Decimal
    quality_grade: str
    price_per_kg: Money
    temperature_range: TemperatureRange
    pickup_location: GeoCoordinates
    delivery_location: GeoCoordinates
    delivery_window_start: datetime
    delivery_window_end: datetime
    penalty_per_hour_delay: Money
    penalty_per_excursion_hour: Money
    #: The listing category this deal draws stock from. None only on contracts drafted
    #: before the field existed.
    product_category: str | None = None

    def __post_init__(self) -> None:
        if self.product_category is not None and self.product_category not in PRODUCT_CATEGORIES:
            raise InvariantViolationException(
                f"Product category must be one of: {', '.join(PRODUCT_CATEGORIES)}.",
                details=[{"field": "product_category", "issue": "Unknown category."}],
            )
        if not self.commodity_name.strip():
            raise InvariantViolationException(
                "Commodity name is required.",
                details=[{"field": "commodity_name", "issue": "Cannot be empty."}],
            )
        if not self.quality_grade.strip():
            raise InvariantViolationException(
                "Quality grade is required.",
                details=[{"field": "quality_grade", "issue": "Cannot be empty."}],
            )
        if not math.isfinite(float(self.quantity_kg)) or self.quantity_kg <= Decimal(0):
            raise InvariantViolationException(
                "Contract quantity must be a finite positive number.",
                details=[{"field": "quantity_kg", "issue": "Must be greater than zero."}],
            )
        if not math.isfinite(float(self.price_per_kg.amount)) or self.price_per_kg.amount <= Decimal(0):
            raise InvariantViolationException(
                "Contract price must be a finite positive number.",
                details=[{"field": "price_per_kg", "issue": "Must be greater than zero."}],
            )
        self._validate_temperature()
        self._validate_window()
        self._validate_penalties()

    def _validate_temperature(self) -> None:
        low = self.temperature_range.min_celsius
        high = self.temperature_range.max_celsius
        if not math.isfinite(low) or not math.isfinite(high):
            raise InvariantViolationException(
                "SLA temperature bounds must be finite.",
                details=[{"field": "temperature_range", "issue": "Non-finite bound."}],
            )
        if not -100.0 <= low < high <= 100.0:
            raise InvariantViolationException(
                "SLA temperature bounds must satisfy -100 <= min < max <= 100 Celsius.",
                details=[{"field": "temperature_range", "issue": "Invalid SLA bounds."}],
            )

    def _validate_window(self) -> None:
        start = self.delivery_window_start
        end = self.delivery_window_end
        if start.tzinfo is None or end.tzinfo is None:
            raise InvariantViolationException(
                "Delivery window must use timezone-aware timestamps.",
                details=[{"field": "delivery_window", "issue": "Missing timezone."}],
            )
        if end <= start:
            raise InvariantViolationException(
                "Delivery window end must be strictly after delivery window start.",
                details=[{"field": "delivery_window", "issue": "Invalid expiration window."}],
            )

    def _validate_penalties(self) -> None:
        for field_name, penalty in (
            ("penalty_per_hour_delay", self.penalty_per_hour_delay),
            ("penalty_per_excursion_hour", self.penalty_per_excursion_hour),
        ):
            if not math.isfinite(float(penalty.amount)) or penalty.amount < Decimal(0):
                raise InvariantViolationException(
                    "Penalty amounts cannot be negative or non-finite.",
                    details=[{"field": field_name, "issue": "Invalid penalty."}],
                )
            if penalty.currency != self.price_per_kg.currency:
                raise InvariantViolationException(
                    "All contract monetary values must use the same currency.",
                    details=[{"field": field_name, "issue": "Currency mismatch."}],
                )

    def is_expired(self, *, at: datetime | None = None) -> bool:
        """True once the contractual delivery window has closed."""
        reference = at or datetime.now(self.delivery_window_end.tzinfo)
        return reference > self.delivery_window_end


@dataclass(kw_only=True)
class ContractVersion(BaseEntity):
    """Immutable snapshot of terms at a specific version.

    Amendments are bilateral: a proposed version stays PENDING until the
    counterparty approves it. Only ACTIVE versions may become active terms.
    """

    contract_id: uuid.UUID
    version_number: int
    terms: ContractTerms
    created_by_user_id: uuid.UUID
    change_reason: str = "Initial draft"
    status: str = "PENDING"
    approved_by_user_id: uuid.UUID | None = None
    kind: str = "INITIAL"  # INITIAL, COUNTER or AMENDMENT
    proposed_by: str | None = None  # BUYER or SELLER; None on versions written before counters
