from __future__ import annotations

from typing import Protocol

from perichain.domain.common.value_objects import GeoCoordinates


class IGeocoder(Protocol):
    """Turns a postal code into coordinates. ``None`` means unknown (never an exception)."""

    def lookup(self, *, country: str, pin_code: str) -> GeoCoordinates | None: ...
