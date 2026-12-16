"""Phase 1b on real PostgreSQL: approval is atomic, private, and audited under RLS."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from tests.helpers import (
    ADMIN_EMAIL,
    ADMIN_PASSWORD,
    provision_admin_in_db,
    register_payload,
    unique_phone,
)
from tests.unit.test_registration_review import DETAILS, PASSWORD

pytestmark = pytest.mark.integration
V1 = "/api/v1"


async def _login(client: httpx.AsyncClient, email: str, password: str = PASSWORD) -> dict[str, str]:
    r = await client.post(f"{V1}/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _otp(client: httpx.AsyncClient, headers: dict[str, str], channel: str) -> None:
    sent = await client.post(f"{V1}/auth/otp/send", json={"channel": channel}, headers=headers)
    done = await client.post(
        f"{V1}/auth/otp/verify",
        json={"challenge_id": sent.json()["challenge_id"], "code": sent.json()["dev_code"]},
        headers=headers,
    )
    assert done.status_code == 200, done.text


async def _submitted(client: httpx.AsyncClient, email: str) -> tuple[dict[str, str], uuid.UUID]:
    phone = unique_phone()
    reg = await client.post(
        f"{V1}/auth/register",
        json=register_payload(email=email, tenant_name=email, phone_number=phone),
    )
    assert reg.status_code == 201, reg.text
    headers = await _login(client, email)
    await _otp(client, headers, "EMAIL")
    await client.post(f"{V1}/onboarding/contact", json={"phone_number": phone}, headers=headers)
    await _otp(client, headers, "PHONE")
    sub = await client.post(f"{V1}/onboarding/designation", json=DETAILS, headers=headers)
    assert sub.status_code == 200, sub.text
    return headers, uuid.UUID(reg.json()["tenant_id"])


async def _scalar(db_env: Any, sql: str, *, scope: str, tenant: Any = None, **params: Any) -> Any:
    async with db_env.engine.begin() as c:
        await c.execute(
            text("SELECT set_config('app.scope', :s, true), set_config('app.tenant_id', :t, true)"),
            {"s": scope, "t": str(tenant) if tenant else ""},
        )
        return await c.scalar(text(sql), params)


@pytest.mark.asyncio
async def test_approval_is_atomic_private_and_audited(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    _, tenant = await _submitted(client, "grower@example.com")
    _, other = await _submitted(client, "other@example.com")
    await provision_admin_in_db(db_env)
    admin = await _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)

    # Profiles are tenant-private; platform sees both; unrelated tenants see none.
    sql = "SELECT count(*) FROM business_profiles"
    assert await _scalar(db_env, sql, scope="platform") == 2
    assert await _scalar(db_env, sql, scope="tenant", tenant=tenant) == 1
    assert await _scalar(db_env, sql, scope="tenant", tenant=uuid.uuid4()) == 0
    assert await _scalar(db_env, sql, scope="system") == 0

    queue = (await client.get(f"{V1}/admin/registrations", headers=admin)).json()
    assert queue["total_count"] == 2
    target = next(i for i in queue["items"] if i["tenant_id"] == str(tenant))
    ok = await client.post(f"{V1}/admin/registrations/{target['application_id']}/approve", headers=admin)
    assert ok.status_code == 200, ok.text

    # One decision changed the application, the user and the profile together.
    q = "SELECT {c} FROM {t} WHERE tenant_id = :t"
    p = {"t": tenant}
    assert await _scalar(db_env, q.format(c="step", t="registration_applications"), scope="platform", **p) == "APPROVED"
    assert await _scalar(db_env, q.format(c="status", t="users"), scope="platform", **p) == "ACTIVE"
    assert await _scalar(db_env, q.format(c="status", t="business_profiles"), scope="platform", **p) == "VERIFIED"
    # The other applicant is untouched.
    assert (
        await _scalar(db_env, q.format(c="step", t="registration_applications"), scope="platform", t=other)
        == "SUBMITTED"
    )

    # The decision is in the applicant's own chain, by the admin, and the chain is intact.
    audit = "SELECT count(*) FROM audit_events WHERE tenant_id = :t AND action = 'ONBOARDING_APPROVED'"
    assert await _scalar(db_env, audit, scope="tenant", tenant=tenant, **p) == 1
    seqs = "SELECT array_agg(sequence ORDER BY sequence) FROM audit_events WHERE tenant_id = :t"
    chain = await _scalar(db_env, seqs, scope="tenant", tenant=tenant, **p)
    assert chain == list(range(1, len(chain) + 1))


@pytest.mark.asyncio
async def test_a_tenant_token_cannot_review_or_see_others(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    headers, _ = await _submitted(client, "snoop@example.com")
    assert (await client.get(f"{V1}/admin/registrations", headers=headers)).status_code == 403
