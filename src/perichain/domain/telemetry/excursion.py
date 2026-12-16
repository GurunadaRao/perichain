from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum

from perichain.domain.common.entity import BaseEntity
from perichain.domain.common.exceptions import InvariantViolationException


class ExcursionSeverity(str, Enum):
    MINOR = "MINOR"
    MODERATE = "MODERATE"
    CRITICAL = "CRITICAL"


@dataclass(kw_only=True)
class Excursion(BaseEntity):
    """Cold-chain temperature excursion event spanning a continuous violation window.

    FR-TLM-001: Every excursion is tenant-scoped and linked to a shipment.
    All timestamps are UTC-aware.
    """

    tenant_id: uuid.UUID
    shipment_id: uuid.UUID
    threshold_min_c: float
    threshold_max_c: float
    started_at: datetime
    ended_at: datetime | None = None
    peak_temperature_c: float
    severity: ExcursionSeverity = ExcursionSeverity.MINOR
    is_active: bool = True

    def __post_init__(self) -> None:
        if self.threshold_min_c > self.threshold_max_c:
            raise InvariantViolationException(
                f"Excursion min threshold ({self.threshold_min_c}°C) cannot exceed max "
                f"threshold ({self.threshold_max_c}°C)."
            )
        # Ensure timestamps are timezone-aware UTC
        if self.started_at.tzinfo is None:
            object.__setattr__(self, "started_at", self.started_at.replace(tzinfo=UTC))
        if self.ended_at is not None and self.ended_at.tzinfo is None:
            object.__setattr__(self, "ended_at", self.ended_at.replace(tzinfo=UTC))

    @property
    def duration_minutes(self) -> float:
        """Computes excursion duration in minutes."""
        end = self.ended_at or datetime.now(self.started_at.tzinfo)
        return (end - self.started_at).total_seconds() / 60.0

    def close(self, resolved_at: datetime) -> None:
        """Closes active excursion window when temperatures return to contractual tolerance."""
        self.ended_at = resolved_at if resolved_at.tzinfo else resolved_at.replace(tzinfo=UTC)
        self.is_active = False

