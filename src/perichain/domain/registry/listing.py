from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from decimal import Decimal

from perichain.domain.catalog.matching import PRODUCT_CATEGORIES
from perichain.domain.common.entity import BaseEntity
from perichain.domain.common.exceptions import InvariantViolationException


@dataclass(kw_only=True)
class Listing(BaseEntity):
    """What a tenant has available. Tenant-private; search reads only the public projection."""

    tenant_id: uuid.UUID
    profile_id: uuid.UUID
    product_category: str
    available_kg: Decimal
    reserved_kg: Decimal = Decimal("0")
    unit: str = "KG"

    def __post_init__(self) -> None:
        self.product_category = self.product_category.strip().upper()
        if self.product_category not in PRODUCT_CATEGORIES:
            raise InvariantViolationException(
                "Unknown product category.",
                details=[{"field": "product_category", "issue": f"Use one of {list(PRODUCT_CATEGORIES)}."}],
            )
        for name in ("available_kg", "reserved_kg"):
            value = getattr(self, name)
            if not math.isfinite(float(value)) or value < 0:
                raise InvariantViolationException(
                    "Quantities must be finite and not negative.",
                    details=[{"field": name, "issue": "Invalid quantity."}],
                )
        if self.reserved_kg > self.available_kg:
            raise InvariantViolationException(
                "Reserved stock cannot exceed available stock.",
                details=[{"field": "available_kg", "issue": "Below the quantity already reserved."}],
            )

    @property
    def free_kg(self) -> Decimal:
        return self.available_kg - self.reserved_kg
