from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from perichain.domain.catalog.models import CounterpartyCandidate
from perichain.domain.common.value_objects import GeoCoordinates


@dataclass(frozen=True, slots=True)
class CounterpartySearchCriteria:
    """Read-only counterparty query. Origin is used as a bounding-box prefilter."""

    requesting_tenant_id: uuid.UUID
    origin: GeoCoordinates
    product_category: str
    country: str
    max_distance_km: float


class ICounterpartySearchPort(Protocol):
    """Narrow read seam for verified, publicly discoverable counterparties."""

    async def search(self, criteria: CounterpartySearchCriteria) -> Sequence[CounterpartyCandidate]: ...
