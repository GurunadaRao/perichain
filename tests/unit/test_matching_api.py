"""Phase 2 HTTP contract for POST /api/v1/catalog/match-demand."""

from __future__ import annotations

import uuid
from typing import cast

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.domain.catalog.models import CounterpartyCandidate
from perichain.domain.common.value_objects import GeoCoordinates
from perichain.infrastructure.geo.candidates import InMemoryCounterpartySearch
from tests.helpers import approve_user, register_payload

PREFIX = "/api/v1/auth"
MATCH_PATH = "/api/v1/catalog/match-demand"
PASSWORD = "StrongPassword!234"

PAYLOAD = {
    "product_category": "strawberry",
    "quantity_kg": 100.0,
    "country": "IN",
    "latitude": 16.5388,
    "longitude": 81.7411,
    "interest_vector": [1.0, 0.0],
    "max_distance_km": 100.0,
    "limit": 5,
}


def _candidate(name: str, latitude: float, longitude: float) -> CounterpartyCandidate:
    return CounterpartyCandidate(
        profile_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        legal_name=name,
        country="IN",
        coordinates=GeoCoordinates(latitude=latitude, longitude=longitude),
        capability_vector=(1.0, 0.0),
        verification_status="VERIFIED",
        product_category="STRAWBERRY",
        available_kg=250.0,
    )


async def _register_and_login(client: httpx.AsyncClient, services, email: str) -> str:
    response = await client.post(
        f"{PREFIX}/register", json=register_payload(email=email, tenant_name="Matching Test FPO")
    )
    assert response.status_code == 201, response.text
    await approve_user(services, email)
    login = await client.post(f"{PREFIX}/login", json={"email": email, "password": PASSWORD})
    assert login.status_code == 200, login.text
    return str(login.json()["access_token"])


@pytest.mark.asyncio
async def test_match_requires_authentication(client: httpx.AsyncClient) -> None:
    response = await client.post(MATCH_PATH, json=PAYLOAD)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"


@pytest.mark.asyncio
async def test_match_returns_ranked_transparent_results(client, services) -> None:
    search = cast(InMemoryCounterpartySearch, services.counterparty_search_factory(cast(AsyncSession, None)))
    search.add(_candidate("Near Farm", 16.55, 81.75))
    search.add(_candidate("Far Farm", 16.90, 81.10))
    token = await _register_and_login(client, services, "matcher@example.com")

    response = await client.post(
        MATCH_PATH, json=PAYLOAD, headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["product_category"] == "STRAWBERRY"
    assert body["evaluated_count"] == 2
    assert [item["legal_name"] for item in body["items"]] == ["Near Farm", "Far Farm"]
    first = body["items"][0]
    for field in (
        "profile_id",
        "legal_name",
        "country",
        "verification_status",
        "available_kg",
        "distance_km",
        "s_geo",
        "s_nat",
        "s_int",
        "s_total",
        "factors",
    ):
        assert field in first
    assert "tenant_id" not in first
    assert first["s_nat"] == 1.0
    assert first["s_total"] > body["items"][1]["s_total"]


@pytest.mark.asyncio
async def test_match_rejects_invalid_payload(client, services) -> None:
    token = await _register_and_login(client, services, "invalid-payload@example.com")
    payload = {**PAYLOAD, "interest_vector": ["not-a-number"]}
    response = await client.post(
        MATCH_PATH, json=payload, headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert any(
        detail["field"].startswith("interest_vector") for detail in body["error"]["details"]
    )
