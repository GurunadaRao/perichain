from __future__ import annotations

import uuid
from typing import Protocol

from perichain.domain.telemetry.event import TelemetryEvent
from perichain.domain.telemetry.excursion import Excursion


class ITelemetryIngestionPort(Protocol):
    """Port for high-throughput batch and single telemetry event persistence."""

    async def ingest_event(self, event: TelemetryEvent) -> bool:
        """Persists a telemetry event. Returns True if persisted, False if duplicate."""
        ...

    async def ingest_batch(self, events: list[TelemetryEvent]) -> int:
        """Batch-persists telemetry events, returning the number of newly stored non-duplicate events."""
        ...


class ITelemetryQueryPort(Protocol):
    """Port for telemetry time-series and excursion querying."""

    async def get_latest_reading(self, shipment_id: uuid.UUID) -> TelemetryEvent | None: ...
    async def get_shipment_history(self, shipment_id: uuid.UUID, limit: int = 500) -> list[TelemetryEvent]: ...
    async def get_active_excursion(self, shipment_id: uuid.UUID) -> Excursion | None: ...
    async def save_excursion(self, excursion: Excursion) -> None: ...

