import uuid
from datetime import UTC, datetime

import pytest

from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.common.value_objects import GeoCoordinates
from perichain.domain.telemetry.event import TelemetryEvent


def test_telemetry_deduplication_key_is_deterministic():
    tenant_id = uuid.uuid4()
    shipment_id = uuid.uuid4()
    recorded_at = datetime(2026, 11, 14, 10, 0, 0, tzinfo=UTC)
    coords = GeoCoordinates(latitude=16.5062, longitude=80.6480)

    event1 = TelemetryEvent(
        tenant_id=tenant_id,
        shipment_id=shipment_id,
        device_id="DEV-001",
        recorded_at=recorded_at,
        temperature_c=6.5,
        humidity_rh=85.0,
        location=coords,
        battery_percent=90.0,
    )

    event2 = TelemetryEvent(
        tenant_id=tenant_id,
        shipment_id=shipment_id,
        device_id="DEV-001",
        recorded_at=recorded_at,
        temperature_c=6.5,
        humidity_rh=85.0,
        location=coords,
        battery_percent=90.0,
    )

    assert event1.deduplication_key == event2.deduplication_key


def test_telemetry_implausible_temperature_raises_exception():
    with pytest.raises(InvariantViolationException) as exc_info:
        TelemetryEvent(
            tenant_id=uuid.uuid4(),
            shipment_id=uuid.uuid4(),
            device_id="DEV-001",
            recorded_at=datetime.now(UTC),
            temperature_c=120.0,  # Implausible sensor reading
            humidity_rh=50.0,
            location=GeoCoordinates(latitude=10.0, longitude=20.0),
            battery_percent=80.0,
        )
    assert "Implausible temperature" in str(exc_info.value)

