"""AT-003 — Geospatial and commodity matching acceptance criteria.

Covers verified-coordinate distance, score transparency, radius filtering and
verification filtering through the public API with dependency-free adapters.
"""

from __future__ import annotations

import math
import uuid
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.domain.catalog.models import CounterpartyCandidate
from perichain.domain.common.value_objects import GeoCoordinates
from perichain.infrastructure.geo.candidates import InMemoryCounterpartySearch
from tests.helpers import approve_user, register_payload

MATCH_PATH = "/api/v1/catalog/match-demand"
PASSWORD = "StrongPassword!234"


def _candidate(
    *,
    name: str,
    latitude: float,
    longitude: float,
    status: str = "VERIFIED",
    country: str = "IN",
) -> CounterpartyCandidate:
    return CounterpartyCandidate(
        profile_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        legal_name=name,
        country=country,
        coordinates=GeoCoordinates(latitude=latitude, longitude=longitude),
        capability_vector=(1.0, 0.0),
        verification_status=status,
        product_category="STRAWBERRY",
        available_kg=1000.0,
    )


@pytest.mark.asyncio
async def test_at003_match_transparency_and_filters(client, services) -> None:
    search = cast(InMemoryCounterpartySearch, services.counterparty_search_factory(cast(AsyncSession, None)))
    search.add(_candidate(name="Bhimavaram Farm", latitude=16.5388, longitude=81.7411))
    search.add(_candidate(name="Hyderabad Hub", latitude=17.3850, longitude=78.4867))
    search.add(
        _candidate(
            name="Unverified Farm",
            latitude=16.54,
            longitude=81.74,
            status="PENDING_REVIEW",
        )
    )

    registered = await client.post(
        "/api/v1/auth/register",
        json=register_payload(email="at003@example.com", tenant_name="AT003 Buyer FPO"),
    )
    assert registered.status_code == 201
    await approve_user(services, "at003@example.com")
    login = await client.post(
        "/api/v1/auth/login", json={"email": "at003@example.com", "password": PASSWORD}
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    response = await client.post(
        MATCH_PATH,
        json={
            "product_category": "strawberry",
            "quantity_kg": 500,
            "country": "IN",
            "latitude": 16.5388,
            "longitude": 81.7411,
            "interest_vector": [1.0, 0.0],
            "max_distance_km": 500,
            "limit": 10,
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["evaluated_count"] == 2
    assert [item["legal_name"] for item in body["items"]] == ["Bhimavaram Farm", "Hyderabad Hub"]

    coincident = body["items"][0]
    assert coincident["distance_km"] == 0.0
    assert coincident["s_geo"] == 1.0
    assert coincident["s_nat"] == 1.0
    assert coincident["s_int"] == 1.0
    assert coincident["s_total"] == 1.0
    assert any("distance_km=0.00" in factor for factor in coincident["factors"])

    distant = body["items"][1]
    assert distant["distance_km"] == pytest.approx(358.6846, abs=0.01)
    assert distant["s_geo"] == pytest.approx(1.0 / (358.6846 + 1.0), abs=1e-6)
    assert distant["s_total"] == pytest.approx(
        0.60 * distant["s_geo"] + 0.20 * distant["s_nat"] + 0.20 * distant["s_int"],
        abs=1e-9,
    )
    assert not math.isnan(distant["s_total"])
