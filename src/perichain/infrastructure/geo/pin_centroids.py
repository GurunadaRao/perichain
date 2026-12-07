from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path

from perichain.application.ports.geocoding import IGeocoder
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.common.value_objects import GeoCoordinates

_CSV = Path(__file__).with_name("pin_centroids.csv")
# Coarse India bounding box; (0, 0) and anything outside is a data error, not a place.
_LAT = (6.0, 37.6)
_LON = (68.0, 97.5)


def india_coordinates(latitude: float, longitude: float) -> GeoCoordinates:
    if not (_LAT[0] <= latitude <= _LAT[1] and _LON[0] <= longitude <= _LON[1]):
        raise InvariantViolationException("Coordinates are outside India.")
    return GeoCoordinates(latitude=latitude, longitude=longitude)


@lru_cache(maxsize=1)
def _table(path: Path = _CSV) -> dict[str, GeoCoordinates]:
    with path.open(encoding="utf-8") as handle:
        rows = csv.DictReader(line for line in handle if not line.startswith("#"))
        table: dict[str, GeoCoordinates] = {}
        for row in rows:
            try:
                table[row["pin_code"]] = india_coordinates(
                    float(row["latitude"]), float(row["longitude"])
                )
            except (ValueError, InvariantViolationException):
                continue  # a bad row makes that PIN unknown; it never breaks the others
        return table


class PinCentroidGeocoder(IGeocoder):
    """Static PIN -> centroid lookup. India only; unknown PIN or country -> ``None``."""

    def lookup(self, *, country: str, pin_code: str) -> GeoCoordinates | None:
        if country.strip().upper() != "IN":
            return None
        return _table().get(pin_code.strip())
