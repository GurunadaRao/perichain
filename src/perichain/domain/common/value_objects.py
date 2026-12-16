from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal

from perichain.domain.common.exceptions import InvariantViolationException


@dataclass(frozen=True)
class Money:
    """Immutable money value object with currency."""

    amount: Decimal
    currency: str = "USD"

    def __post_init__(self) -> None:
        if self.amount < Decimal("0.00"):
            raise InvariantViolationException("Money amount cannot be negative.")
        if len(self.currency) != 3:
            raise InvariantViolationException("Currency code must be a 3-letter ISO code.")


@dataclass(frozen=True)
class GeoCoordinates:
    """Immutable WGS-84 geographic coordinates."""

    latitude: float
    longitude: float

    def __post_init__(self) -> None:
        if not (-90.0 <= self.latitude <= 90.0):
            raise InvariantViolationException(f"Latitude {self.latitude} must be between -90 and +90.")
        if not (-180.0 <= self.longitude <= 180.0):
            raise InvariantViolationException(f"Longitude {self.longitude} must be between -180 and +180.")

    def distance_to_km(self, other: GeoCoordinates) -> float:
        """Calculate great-circle distance in kilometers using the Haversine formula."""
        r = 6371.0  # Earth's mean radius in km
        lat1, lon1 = math.radians(self.latitude), math.radians(self.longitude)
        lat2, lon2 = math.radians(other.latitude), math.radians(other.longitude)

        dlat = lat2 - lat1
        dlon = lon2 - lon1

        a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
        return r * c


@dataclass(frozen=True)
class TemperatureRange:
    """Cold-chain temperature constraint in Celsius."""

    min_celsius: float
    max_celsius: float

    def __post_init__(self) -> None:
        if self.min_celsius > self.max_celsius:
            raise InvariantViolationException(
                f"Min temperature ({self.min_celsius}°C) cannot exceed max temperature ({self.max_celsius}°C)."
            )

    def is_excursion(self, reading_celsius: float) -> bool:
        """Determines if a given temperature reading is outside the contractual range."""
        return reading_celsius < self.min_celsius or reading_celsius > self.max_celsius

