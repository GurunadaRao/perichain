from __future__ import annotations

import uuid
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class MatchDemandCommand:
    """Stateless demand specification supplied by an authenticated buyer."""

    product_category: str
    quantity_kg: float
    country: str
    latitude: float
    longitude: float
    interest_vector: tuple[float, ...]
    max_distance_km: float | None = None
    limit: int | None = None


@dataclass(frozen=True, slots=True)
class CandidateMatch:
    """Public match result: no tenant id or private profile data is included."""

    profile_id: uuid.UUID
    legal_name: str
    country: str
    verification_status: str
    available_kg: float
    distance_km: float
    s_geo: float
    s_nat: float
    s_int: float
    s_total: float
    factors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MatchDemandResult:
    tenant_id: uuid.UUID
    product_category: str
    evaluated_count: int
    items: tuple[CandidateMatch, ...]
