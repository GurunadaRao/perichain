"""Phase 2 on real PostgreSQL: search across tenants, owner-write RLS, suspension, scale."""

from __future__ import annotations

import time
import uuid
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import insert, text
from sqlalchemy.exc import DBAPIError

from perichain.application.registry.use_cases import ProjectMatchCandidatesUseCase
from perichain.domain.catalog.matching import category_vector
from perichain.infrastructure.database.engine import apply_rls_context
from perichain.infrastructure.database.models import MatchCandidateModel
from perichain.infrastructure.geo.candidates import SQLAlchemyCandidateProjection
from perichain.infrastructure.persistence.sqlalchemy_repositories import (
    SQLAlchemyBusinessProfileRepository,
    SQLAlchemyListingRepository,
)
from tests.helpers import ADMIN_EMAIL, ADMIN_PASSWORD, approve_user_in_db, provision_admin_in_db
from tests.integration.test_registration_review_integration import _login, _scalar, _submitted
from tests.unit.test_registry import PRIVATE, SEARCH

pytestmark = pytest.mark.integration
V1 = "/api/v1"


async def _approve_all(client: httpx.AsyncClient, db_env: Any) -> dict[str, str]:
    await provision_admin_in_db(db_env)
    admin = await _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    for item in (await client.get(f"{V1}/admin/registrations", headers=admin)).json()["items"]:
        ok = await client.post(f"{V1}/admin/registrations/{item['application_id']}/approve", headers=admin)
        assert ok.status_code == 200, ok.text
    return admin


async def _stock(client: httpx.AsyncClient, email: str, kg: str = "500") -> dict[str, str]:
    from tests.integration.test_registration_review_integration import PASSWORD

    headers = await _login(client, email, PASSWORD)
    r = await client.post(
        f"{V1}/registry/listings",
        json={"product_category": "STRAWBERRY", "available_kg": kg},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return headers


async def _search_as_new_buyer(client: httpx.AsyncClient, db_env: Any, email: str) -> httpx.Response:
    from tests.helpers import register_payload, unique_phone

    await client.post(
        f"{V1}/auth/register",
        json=register_payload(email=email, tenant_name=email, phone_number=unique_phone()),
    )
    await approve_user_in_db(db_env, email)
    buyer = await _login(client, email, "StrongPassword!234")
    return await client.post(f"{V1}/catalog/match-demand", json=SEARCH, headers=buyer)


@pytest.mark.asyncio
async def test_other_tenant_finds_a_listing_and_listings_stay_private(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    _, tenant = await _submitted(client, "grower@example.com")
    await _approve_all(client, db_env)
    await _stock(client, "grower@example.com", "750.5")

    found = await _search_as_new_buyer(client, db_env, "buyer@example.com")
    assert found.status_code == 200, found.text
    assert [i["available_kg"] for i in found.json()["items"]] == [750.5]
    assert not any(secret in found.text for secret in PRIVATE)

    # listings: only the owner reads them (no platform, no other tenant, no system).
    sql = "SELECT count(*) FROM listings"
    assert await _scalar(db_env, sql, scope="tenant", tenant=tenant) == 1
    assert await _scalar(db_env, sql, scope="tenant", tenant=uuid.uuid4()) == 0
    assert await _scalar(db_env, sql, scope="platform") == 0
    assert await _scalar(db_env, sql, scope="system") == 0


@pytest.mark.asyncio
async def test_unknown_pin_is_not_searchable_live(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    await _submitted(client, "lost@example.com")
    async with db_env.engine.begin() as c:  # an unmapped PIN, set before approval
        await c.execute(text("SELECT set_config('app.scope','platform',true)"))
        await c.execute(text("UPDATE business_profiles SET pin_code='999999'"))
    await _approve_all(client, db_env)
    await _stock(client, "lost@example.com")
    assert (
        await _scalar(db_env, "SELECT geocode_status FROM business_profiles", scope="platform") == "FAILED"
    )
    assert (await _search_as_new_buyer(client, db_env, "b2@example.com")).json()["items"] == []


async def _insert_candidate(db_env: Any, *, as_tenant: uuid.UUID, row_tenant: uuid.UUID, profile_id: uuid.UUID) -> None:
    async with db_env.session_factory() as session:
        await apply_rls_context(session, tenant_id=as_tenant, scope="tenant")
        session.add(
            MatchCandidateModel(
                id=uuid.uuid4(),
                tenant_id=row_tenant,
                profile_id=profile_id,
                legal_name="Forged",
                country="IN",
                latitude=16.5,
                longitude=81.5,
                capability_vector=list(category_vector("STRAWBERRY")),
                verification_status="VERIFIED",
                product_category="STRAWBERRY",
                available_kg=Decimal("1"),
                status="ACTIVE",
            )
        )
        await session.flush()


@pytest.mark.asyncio
async def test_a_tenant_cannot_forge_search_rows(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    _, approved_tenant = await _submitted(client, "real@example.com")
    _, pending_tenant = await _submitted(client, "pending@example.com")
    # Approve only the first applicant.
    await provision_admin_in_db(db_env)
    admin = await _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    queue = (await client.get(f"{V1}/admin/registrations", headers=admin)).json()["items"]
    target = next(i for i in queue if i["tenant_id"] == str(approved_tenant))
    await client.post(f"{V1}/admin/registrations/{target['application_id']}/approve", headers=admin)

    def profile_of(tenant: uuid.UUID):
        return _scalar(db_env, "SELECT id FROM business_profiles WHERE tenant_id = :t",
                       scope="platform", t=tenant)

    approved_profile, pending_profile = await profile_of(approved_tenant), await profile_of(pending_tenant)

    # 1. Writing a row for another tenant is refused.
    with pytest.raises(DBAPIError, match="row-level security"):
        await _insert_candidate(db_env, as_tenant=pending_tenant, row_tenant=approved_tenant, profile_id=approved_profile)
    # 2. A tenant whose profile is not VERIFIED cannot write a VERIFIED row for itself.
    with pytest.raises(DBAPIError, match="row-level security"):
        await _insert_candidate(db_env, as_tenant=pending_tenant, row_tenant=pending_tenant, profile_id=pending_profile)
    # 3. Positive control: the verified owner may.
    await _insert_candidate(db_env, as_tenant=approved_tenant, row_tenant=approved_tenant, profile_id=approved_profile)


@pytest.mark.asyncio
async def test_suspension_removes_the_search_rows(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    _, tenant = await _submitted(client, "susp@example.com")
    await _approve_all(client, db_env)
    await _stock(client, "susp@example.com")
    rows = "SELECT count(*) FROM match_candidates WHERE tenant_id = :t"
    assert await _scalar(db_env, rows, scope="platform", t=tenant) == 1

    async with db_env.engine.begin() as c:
        await c.execute(text("SELECT set_config('app.scope','platform',true)"))
        await c.execute(text("UPDATE business_profiles SET status='SUSPENDED' WHERE tenant_id = :t"), {"t": tenant})
    async with db_env.session_factory() as session:
        await apply_rls_context(session, tenant_id=tenant, scope="tenant")
        await ProjectMatchCandidatesUseCase(
            profiles=SQLAlchemyBusinessProfileRepository(session),
            listings=SQLAlchemyListingRepository(session),
            projection=SQLAlchemyCandidateProjection(session),
        ).execute(tenant)
        await session.commit()
    assert await _scalar(db_env, rows, scope="platform", t=tenant) == 0
    assert (await _search_as_new_buyer(client, db_env, "b3@example.com")).json()["items"] == []


@pytest.mark.asyncio
async def test_search_time_at_100k_candidates_is_measured(db_env) -> None:
    """Measured and printed, not asserted (plan: target < 300 ms; see the phase log)."""
    client: httpx.AsyncClient = db_env.client
    _, tenant = await _submitted(client, "scale@example.com")
    await _approve_all(client, db_env)
    await _stock(client, "scale@example.com")

    vector = list(category_vector("STRAWBERRY"))
    rows = [
        {
            "id": uuid.uuid4(), "tenant_id": tenant, "profile_id": uuid.uuid4(),
            "legal_name": f"Seed {i}", "country": "IN",
            "latitude": 8.0 + (i % 270) / 10.0, "longitude": 70.0 + (i % 250) / 10.0,
            "capability_vector": vector, "verification_status": "VERIFIED",
            "product_category": "STRAWBERRY", "available_kg": Decimal("100"), "status": "ACTIVE",
        }
        for i in range(100_000)
    ]
    async with db_env.session_factory() as session:
        await apply_rls_context(session, tenant_id=None, scope="platform")
        for start in range(0, len(rows), 5_000):
            await session.execute(insert(MatchCandidateModel), rows[start : start + 5_000])
        await session.commit()
        await session.execute(text("ANALYZE match_candidates"))

    buyer = await _login(client, "scale@example.com", "StrongPassword!234")
    elapsed = []
    for _ in range(3):
        started = time.perf_counter()
        response = await client.post(f"{V1}/catalog/match-demand", json=SEARCH, headers=buyer)
        elapsed.append((time.perf_counter() - started) * 1000)
        assert response.status_code == 200, response.text
    print(f"\nSEARCH_MS_AT_100K runs={[round(x) for x in elapsed]}")
    assert response.json()["items"]


@pytest.mark.asyncio
async def test_admin_suspends_and_reinstates_and_a_business_cannot_do_it_itself(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    _, tenant = await _submitted(client, "guard@example.com")

    async def as_tenant(sql: str) -> None:
        async with db_env.engine.begin() as c:
            await c.execute(
                text("SELECT set_config('app.scope','tenant',true), set_config('app.tenant_id',:t,true)"),
                {"t": str(tenant)},
            )
            await c.execute(text(sql))

    with pytest.raises(DBAPIError):  # verifying itself while awaiting review
        await as_tenant("UPDATE business_profiles SET status='VERIFIED'")

    admin = await _approve_all(client, db_env)
    owner = await _stock(client, "guard@example.com")
    rows = "SELECT count(*) FROM match_candidates WHERE tenant_id = :t"

    async def admin_does(verb: str) -> httpx.Response:
        url = f"{V1}/admin/businesses/{tenant}/{verb}"
        return await client.post(url, json={"reason": "Document check"}, headers=admin)

    assert (await admin_does("reinstate")).status_code == 400  # not suspended
    assert (await admin_does("suspend")).json()["status"] == "SUSPENDED"
    assert await _scalar(db_env, rows, scope="platform", t=tenant) == 0
    with pytest.raises(DBAPIError):  # un-suspending itself
        await as_tenant("UPDATE business_profiles SET status='VERIFIED'")
    blocked = await client.post(
        f"{V1}/registry/listings", json={"product_category": "GRAIN", "available_kg": "5"}, headers=owner
    )
    assert blocked.status_code == 400

    assert (await admin_does("reinstate")).json()["status"] == "VERIFIED"
    assert (await client.get(f"{V1}/registry/listings", headers=owner)).status_code == 200
    assert await _scalar(db_env, rows, scope="platform", t=tenant) == 1
