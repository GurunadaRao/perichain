from __future__ import annotations

import math
import uuid
from collections.abc import Sequence
from decimal import Decimal

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.ports.matching import (
    CounterpartySearchCriteria,
    ICounterpartySearchPort,
)
from perichain.application.ports.repositories import (
    ICandidateProjection,
    IPublicDirectory,
    PublicBusiness,
)
from perichain.domain.catalog.models import (
    MATCHABLE_VERIFICATION_STATUSES,
    CounterpartyCandidate,
)
from perichain.domain.common.value_objects import GeoCoordinates
from perichain.infrastructure.database.models import MatchCandidateModel

#: Degrees per kilometre at the equator; used only as a cheap bounding-box
#: prefilter. The authoritative distance is the domain Haversine calculation.
_KM_PER_DEGREE = 111.0
_VERIFIED_STATUSES = tuple(sorted(MATCHABLE_VERIFICATION_STATUSES))


def _bounding_box(origin: GeoCoordinates, radius_km: float) -> tuple[float, float, float, float]:
    lat_delta = radius_km / _KM_PER_DEGREE
    longitude_scale = max(math.cos(math.radians(origin.latitude)), 0.01)
    lon_delta = min(180.0, radius_km / (_KM_PER_DEGREE * longitude_scale))
    return (
        max(-90.0, origin.latitude - lat_delta),
        min(90.0, origin.latitude + lat_delta),
        max(-180.0, origin.longitude - lon_delta),
        min(180.0, origin.longitude + lon_delta),
    )


def _matches_prefilter(candidate: CounterpartyCandidate, criteria: CounterpartySearchCriteria) -> bool:
    min_lat, max_lat, min_lon, max_lon = _bounding_box(criteria.origin, criteria.max_distance_km)
    return (
        candidate.verification_status in MATCHABLE_VERIFICATION_STATUSES
        and candidate.product_category.strip().upper() == criteria.product_category
        and candidate.available_kg > 0
        and min_lat <= candidate.coordinates.latitude <= max_lat
        and min_lon <= candidate.coordinates.longitude <= max_lon
    )


class InMemoryCounterpartySearch(ICounterpartySearchPort, ICandidateProjection):
    """LSP-compatible in-memory adapter for pure unit and API tests."""

    def __init__(self) -> None:
        self._items: dict[uuid.UUID, CounterpartyCandidate] = {}

    def add(self, candidate: CounterpartyCandidate) -> None:
        self._items[candidate.profile_id] = candidate

    async def replace_for_tenant(
        self, tenant_id: uuid.UUID, candidates: Sequence[CounterpartyCandidate]
    ) -> None:
        self._items = {k: v for k, v in self._items.items() if v.tenant_id != tenant_id}
        for candidate in candidates:  # keyed by profile+category so one profile can list several
            self._items[uuid.uuid5(candidate.profile_id, candidate.product_category)] = candidate

    async def search(self, criteria: CounterpartySearchCriteria) -> list[CounterpartyCandidate]:
        # No limit here: ranking and slicing belong to the use case so that a
        # prefilter can never silently discard a higher-scoring candidate.
        return [
            candidate
            for candidate in self._items.values()
            if _matches_prefilter(candidate, criteria)
        ]


def _to_domain(row: MatchCandidateModel) -> CounterpartyCandidate:
    return CounterpartyCandidate(
        profile_id=row.profile_id,
        tenant_id=row.tenant_id,
        legal_name=row.legal_name,
        country=row.country,
        coordinates=GeoCoordinates(latitude=row.latitude, longitude=row.longitude),
        capability_vector=tuple(float(value) for value in row.capability_vector),
        verification_status=row.verification_status,
        product_category=row.product_category,
        available_kg=float(row.available_kg),
    )


class SQLAlchemyCounterpartySearch(ICounterpartySearchPort):
    """Read-only adapter over the public candidate projection.

    RLS limits visibility to verified public rows or the caller's own tenant.
    The explicit OR predicate mirrors that rule so the query is safe even when
    executed outside the request middleware.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def search(self, criteria: CounterpartySearchCriteria) -> list[CounterpartyCandidate]:
        min_lat, max_lat, min_lon, max_lon = _bounding_box(criteria.origin, criteria.max_distance_km)
        statement = (
            select(MatchCandidateModel)
            .where(
                MatchCandidateModel.product_category == criteria.product_category,
                MatchCandidateModel.status == "ACTIVE",
                MatchCandidateModel.available_kg > 0,
                MatchCandidateModel.latitude.between(min_lat, max_lat),
                MatchCandidateModel.longitude.between(min_lon, max_lon),
                or_(
                    MatchCandidateModel.tenant_id == criteria.requesting_tenant_id,
                    MatchCandidateModel.verification_status.in_(_VERIFIED_STATUSES),
                ),
            )
        )
        rows = (await self._session.execute(statement)).scalars().all()
        return [_to_domain(row) for row in rows]


class SQLAlchemyCandidateProjection(ICandidateProjection):
    """Rebuilds one tenant's public rows inside the caller's transaction (RLS enforces who)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def replace_for_tenant(
        self, tenant_id: uuid.UUID, candidates: Sequence[CounterpartyCandidate]
    ) -> None:
        await self._session.execute(
            delete(MatchCandidateModel).where(MatchCandidateModel.tenant_id == tenant_id)
        )
        for c in candidates:
            self._session.add(
                MatchCandidateModel(
                    id=uuid.uuid4(),
                    tenant_id=c.tenant_id,
                    profile_id=c.profile_id,
                    legal_name=c.legal_name,
                    country=c.country,
                    latitude=c.coordinates.latitude,
                    longitude=c.coordinates.longitude,
                    capability_vector=list(c.capability_vector),
                    verification_status=c.verification_status,
                    product_category=c.product_category,
                    available_kg=Decimal(str(c.available_kg)),
                    status="ACTIVE",
                )
            )
        await self._session.flush()


class SQLAlchemyPublicDirectory(IPublicDirectory):
    """Looks a business up in the public projection only (name and ids, nothing private)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_by_profile(self, profile_id: uuid.UUID) -> PublicBusiness | None:
        row = (
            await self._session.execute(
                select(MatchCandidateModel.tenant_id, MatchCandidateModel.legal_name)
                .where(
                    MatchCandidateModel.profile_id == profile_id,
                    MatchCandidateModel.status == "ACTIVE",
                    MatchCandidateModel.verification_status.in_(_VERIFIED_STATUSES),
                )
                .limit(1)
            )
        ).first()
        return None if row is None else PublicBusiness(
            tenant_id=row.tenant_id, profile_id=profile_id, legal_name=row.legal_name
        )
