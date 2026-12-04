from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from perichain.domain.common.entity import BaseEntity
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.common.value_objects import GeoCoordinates


@dataclass(kw_only=True)
class TelemetryEvent(BaseEntity):
    """Raw telemetry sensor reading emitted by an IoT tracking device.

    FR-TLM-002: Every event has a deterministic deduplication key (hash of
    device_id + recorded_at) to prevent double-persisting or re-triggering
    excursion alerts on duplicate submissions.
    """

    tenant_id: uuid.UUID
    shipment_id: uuid.UUID
    device_id: str
    recorded_at: datetime
    temperature_c: float
    humidity_rh: float  # percentage relative humidity
    location: GeoCoordinates
    battery_percent: float
    source: str = "iot_device"

    def __post_init__(self) -> None:
        if not (-50.0 <= self.temperature_c <= 80.0):
            raise InvariantViolationException(
                f"Implausible temperature {self.temperature_c}°C outside sensor operating bounds."
            )
        if not (0.0 <= self.humidity_rh <= 100.0):
            raise InvariantViolationException(
                f"Humidity percentage {self.humidity_rh}% must be between 0 and 100."
            )
        if not (0.0 <= self.battery_percent <= 100.0):
            raise InvariantViolationException(
                f"Battery level {self.battery_percent}% must be between 0 and 100."
            )
        # Ensure recorded_at is timezone-aware UTC
        if self.recorded_at.tzinfo is None:
            object.__setattr__(self, "recorded_at", self.recorded_at.replace(tzinfo=timezone.utc))

    @property
    def deduplication_key(self) -> str:
        """Deterministic deduplication key per FR-TLM-002: hash(device_id + recorded_at).

        This ensures that identical readings from the same device at the same
        timestamp are always deduplicated, regardless of shipment context.
        """
        raw = f"{self.device_id}:{self.recorded_at.isoformat()}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @property
    def is_excursion(self) -> bool:
        """Flag indicating if the reading exceeds contractual temperature thresholds.

        Excursion evaluation is performed by the application use case against
        contract terms; this property simply exposes the conceptual flag.
        """
        return False  # evaluated separately by ProcessExcursionsUseCase

