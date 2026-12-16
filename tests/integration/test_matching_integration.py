"""Phase 2 matching read model against PostgreSQL row-level security."""

from __future__ import annotations

import uuid
from decimal import Decimal

import httpx
import pytest

from perichain.infrastructure.database.engine import apply_rls_context
from perichain.infrastructure.database.models import MatchCandidateModel, TenantModel
from tests.helpers import approve_user_in_db, register_payload

MATCH_PATH = "/api/v1/catalog/match-demand"
PASSWORD = "StrongPassword!234"

PAYLOAD = {
    "product_category": "STRAWBERRY",
    "quantity_kg": 100.0,
    "country": "IN",
    "latitude": 16.5388,
    "longitude": 81.7411,
    "interest_vector": [1.0, 0.0],
    "max_distance_km": 100.0,
    "limit": 10,
}


def _candidate(tenant_id: uuid.UUID, name: str, verification_status: str) -> MatchCandidateModel:
    return MatchCandidateModel(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        profile_id=uuid.uuid4(),
        legal_name=name,
        country="IN",
        latitude=16.55,
        longitude=81.75,
        capability_vector=[1.0, 0.0],
        verification_status=verification_status,
        product_category="STRAWBERRY",
        available_kg=Decimal("500.000"),
        status="ACTIVE",
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_rls_exposes_only_verified_public_candidates(db_env) -> None:
    client: httpx.AsyncClient = db_env.client

    registered = await client.post(
        "/api/v1/auth/register",
        json=register_payload(email="match-rls@example.com", tenant_name="RLS Buyer FPO"),
    )
    assert registered.status_code == 201, registered.text
    buyer_tenant = uuid.UUID(str(registered.json()["tenant_id"]))
    await approve_user_in_db(db_env, "match-rls@example.com")
    login = await client.post(
        "/api/v1/auth/login", json={"email": "match-rls@example.com", "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    other_tenant = uuid.uuid4()
    async with db_env.session_factory() as session:
        await apply_rls_context(session, tenant_id=None, scope="system")
        session.add(
            TenantModel(id=other_tenant, name="Other Supplier FPO", status="ACTIVE", settings={})
        )
        await session.flush()
        await apply_rls_context(session, tenant_id=None, scope="platform")
        session.add_all(
            [
                _candidate(other_tenant, "Verified Other Tenant", "VERIFIED"),
                _candidate(other_tenant, "Unverified Other Tenant", "PENDING_REVIEW"),
                _candidate(buyer_tenant, "Own Tenant Candidate", "KYC_VERIFIED"),
            ]
        )
        await session.commit()

    response = await client.post(MATCH_PATH, json=PAYLOAD, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["evaluated_count"] == 2
    assert {item["legal_name"] for item in body["items"]} == {
        "Verified Other Tenant",
        "Own Tenant Candidate",
    }
    assert all("tenant_id" not in item for item in body["items"])
