"""MatchDemandUseCase orchestration, filtering and tenant-safe output."""

from __future__ import annotations

import dataclasses
import uuid

import pytest

from perichain.application.matching.dto import MatchDemandCommand
from perichain.application.matching.policy import MatchingPolicy
from perichain.application.matching.use_case import MatchDemandUseCase
from perichain.domain.catalog.models import CounterpartyCandidate
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.common.value_objects import GeoCoordinates
from perichain.infrastructure.geo.candidates import InMemoryCounterpartySearch

ORIGIN_LAT = 16.5388
ORIGIN_LON = 81.7411
BUYER_TENANT = uuid.UUID("11111111-1111-4111-8111-111111111111")


def _candidate(
    name: str,
    *,
    latitude: float,
    longitude: float,
    country: str = "IN",
    vector: tuple[float, ...] = (1.0, 0.0),
    status: str = "VERIFIED",
    category: str = "STRAWBERRY",
    available_kg: float = 500.0,
    tenant_id: uuid.UUID | None = None,
) -> CounterpartyCandidate:
    return CounterpartyCandidate(
        profile_id=uuid.uuid4(),
        tenant_id=tenant_id or uuid.uuid4(),
        legal_name=name,
        country=country,
        coordinates=GeoCoordinates(latitude=latitude, longitude=longitude),
        capability_vector=vector,
        verification_status=status,
        product_category=category,
        available_kg=available_kg,
    )


def _command(**overrides: object) -> MatchDemandCommand:
    values: dict[str, object] = {
        "product_category": "strawberry",
        "quantity_kg": 100.0,
        "country": "IN",
        "latitude": ORIGIN_LAT,
        "longitude": ORIGIN_LON,
        "interest_vector": (1.0, 0.0),
        "max_distance_km": 1000.0,
        "limit": 10,
    }
    values.update(overrides)
    return MatchDemandCommand(**values)  # type: ignore[arg-type]


def _use_case(*candidates: CounterpartyCandidate) -> MatchDemandUseCase:
    search = InMemoryCounterpartySearch()
    for candidate in candidates:
        search.add(candidate)
    return MatchDemandUseCase(search=search, policy=MatchingPolicy())


@pytest.mark.asyncio
async def test_near_same_jurisdiction_candidate_ranks_first() -> None:
    near = _candidate("Near Farm", latitude=16.60, longitude=81.80)
    far = _candidate("Far Farm", latitude=17.38, longitude=78.48, country="US")
    result = await _use_case(far, near).execute(tenant_id=BUYER_TENANT, command=_command())

    assert [item.legal_name for item in result.items] == ["Near Farm", "Far Farm"]
    assert result.items[0].s_nat == 1.0
    assert result.items[1].s_nat == 0.0
    assert result.items[0].s_total > result.items[1].s_total


@pytest.mark.asyncio
async def test_unverified_candidates_are_never_returned() -> None:
    for status in ("UNVERIFIED", "PENDING_REVIEW", "SUSPENDED"):
        result = await _use_case(
            _candidate("Unverified", latitude=16.55, longitude=81.75, status=status)
        ).execute(tenant_id=BUYER_TENANT, command=_command())
        assert result.items == ()
    verified = await _use_case(
        _candidate("Verified", latitude=16.55, longitude=81.75, status="KYC_VERIFIED")
    ).execute(tenant_id=BUYER_TENANT, command=_command())
    assert len(verified.items) == 1


@pytest.mark.asyncio
async def test_radius_and_category_filters_are_applied() -> None:
    result = await _use_case(
        _candidate("Distant", latitude=28.6, longitude=77.2),
        _candidate("Wrong Category", latitude=16.55, longitude=81.75, category="GRAIN"),
        _candidate("No Stock", latitude=16.55, longitude=81.75, available_kg=0),
        _candidate("Too Little", latitude=16.55, longitude=81.75, available_kg=99.0),
        _candidate("Eligible", latitude=16.55, longitude=81.75, available_kg=100.0),
    ).execute(tenant_id=BUYER_TENANT, command=_command(max_distance_km=50.0))

    assert [item.legal_name for item in result.items] == ["Eligible"]


@pytest.mark.asyncio
async def test_result_contains_no_tenant_identifier_or_private_fields() -> None:
    other_tenant = uuid.UUID("22222222-2222-4222-8222-222222222222")
    result = await _use_case(
        _candidate("Other Tenant", latitude=16.55, longitude=81.75, tenant_id=other_tenant)
    ).execute(tenant_id=BUYER_TENANT, command=_command())

    assert result.tenant_id == BUYER_TENANT
    assert len(result.items) == 1
    fields = {field.name for field in dataclasses.fields(result.items[0])}
    assert "tenant_id" not in fields
    assert "email" not in fields
    assert "phone_number" not in fields
    assert result.items[0].factors


@pytest.mark.asyncio
async def test_equal_scores_use_deterministic_profile_id_order() -> None:
    first = _candidate("First", latitude=16.55, longitude=81.75)
    second = _candidate("Second", latitude=16.55, longitude=81.75)
    result = await _use_case(first, second).execute(tenant_id=BUYER_TENANT, command=_command(limit=1))

    expected = min((first, second), key=lambda candidate: str(candidate.profile_id))
    assert result.items[0].profile_id == expected.profile_id
    assert result.evaluated_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"interest_vector": (0.0, 0.0)},
        {"quantity_kg": 0.0},
        {"limit": 51},
        {"max_distance_km": -1.0},
    ],
)
async def test_invalid_command_is_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(InvariantViolationException):
        await _use_case().execute(tenant_id=BUYER_TENANT, command=_command(**overrides))
