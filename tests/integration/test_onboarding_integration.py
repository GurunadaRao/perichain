"""Phase 1a on real PostgreSQL + Redis: onboarding under RLS, phone uniqueness, parity."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from tests.helpers import register_payload, unique_phone

pytestmark = pytest.mark.integration

V1 = "/api/v1"
PASSWORD = "StrongPassword!234"


async def _register(client: httpx.AsyncClient, email: str, **kw: Any) -> httpx.Response:
    return await client.post(
        f"{V1}/auth/register", json=register_payload(email=email, tenant_name=email, **kw)
    )


async def _headers(client: httpx.AsyncClient, email: str) -> dict[str, str]:
    login = await client.post(f"{V1}/auth/login", json={"email": email, "password": PASSWORD})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def _verify(client: httpx.AsyncClient, headers: dict[str, str], channel: str) -> None:
    sent = await client.post(f"{V1}/auth/otp/send", json={"channel": channel}, headers=headers)
    assert sent.status_code == 200, sent.text
    done = await client.post(
        f"{V1}/auth/otp/verify",
        json={"challenge_id": sent.json()["challenge_id"], "code": sent.json()["dev_code"]},
        headers=headers,
    )
    assert done.status_code == 200, done.text


async def _scalar(db_env: Any, sql: str, *, scope: str = "system", tenant: Any = None, **params: Any):
    async with db_env.engine.begin() as connection:
        await connection.execute(
            text("SELECT set_config('app.scope', :scope, true), set_config('app.tenant_id', :t, true)"),
            {"scope": scope, "t": str(tenant) if tenant else ""},
        )
        return await connection.scalar(text(sql), params)


@pytest.mark.asyncio
async def test_full_onboarding_flow_and_the_application_is_tenant_private(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    phone = unique_phone()
    first = await _register(client, "flow@example.com", phone_number=phone)
    other = await _register(client, "bystander@example.com")
    assert first.status_code == other.status_code == 201

    headers = await _headers(client, "flow@example.com")
    await _verify(client, headers, "EMAIL")
    contact = await client.post(f"{V1}/onboarding/contact", json={"phone_number": phone}, headers=headers)
    assert contact.status_code == 200 and contact.json()["step"] == "CONTACT_DONE"
    await _verify(client, headers, "PHONE")
    status = await client.get(f"{V1}/onboarding/status", headers=headers)
    assert status.json()["step"] == "PHONE_VERIFIED"

    tenant = uuid.UUID(first.json()["tenant_id"])
    bystander = uuid.UUID(other.json()["tenant_id"])
    sql = "SELECT count(*) FROM registration_applications"
    assert await _scalar(db_env, sql, scope="platform") == 2  # platform admins see both
    assert await _scalar(db_env, sql, scope="tenant", tenant=tenant) == 1  # own row only
    assert await _scalar(db_env, sql, scope="tenant", tenant=bystander) == 1
    assert await _scalar(db_env, sql, scope="tenant", tenant=uuid.uuid4()) == 0
    # Registration (system scope) may insert but not read applications back.
    assert await _scalar(db_env, sql, scope="system") == 0


@pytest.mark.asyncio
async def test_number_owned_by_another_tenant_gives_the_same_answer_as_a_free_number(db_env) -> None:
    """RLS hides the owner from the caller, so only the unique constraint can say 'taken'.
    The savepoint must keep the request usable and the answer must not differ."""
    client: httpx.AsyncClient = db_env.client
    owner_phone = unique_phone()
    assert (await _register(client, "owner@example.com", phone_number=owner_phone)).status_code == 201

    bodies = []
    for email, wanted in (("asks-taken@example.com", owner_phone), ("asks-free@example.com", unique_phone())):
        assert (await _register(client, email)).status_code == 201
        headers = await _headers(client, email)
        await _verify(client, headers, "EMAIL")
        response = await client.post(
            f"{V1}/onboarding/contact", json={"phone_number": wanted}, headers=headers
        )
        assert response.status_code == 200, response.text
        again = await client.get(f"{V1}/onboarding/status", headers=headers)
        bodies.append((response.json(), again.json()))

    assert bodies[0] == bodies[1]  # same response, same later status
    # The owner still holds the number, once.
    assert await _scalar(db_env, "SELECT count(*) FROM users WHERE phone_number = :p", p=owner_phone) == 1
    owner_email = await _scalar(db_env, "SELECT email FROM users WHERE phone_number = :p", p=owner_phone)
    assert owner_email == "owner@example.com"


@pytest.mark.asyncio
async def test_registering_with_a_taken_number_in_another_format_creates_nothing(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    assert (await _register(client, "holder@example.com", phone_number="+919812345678")).status_code == 201
    users_before = await _scalar(db_env, "SELECT count(*) FROM users")
    tenants_before = await _scalar(db_env, "SELECT count(*) FROM tenants")

    clash = await _register(client, "latecomer@example.com", phone_number="09812345678")

    assert clash.status_code == 201
    assert await _scalar(db_env, "SELECT count(*) FROM users") == users_before
    assert await _scalar(db_env, "SELECT count(*) FROM tenants") == tenants_before


@pytest.mark.asyncio
async def test_two_simultaneous_registrations_for_one_number_leave_exactly_one_owner(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    shared = unique_phone()
    responses = await asyncio.gather(
        _register(client, "race-a@example.com", phone_number=shared),
        _register(client, "race-b@example.com", phone_number=shared),
    )

    # Serialised: the second looks like success (201). Truly concurrent: the loser's whole
    # request rolls back (400) with no orphan tenant. Either way there is one owner.
    assert sorted(r.status_code for r in responses) in ([201, 201], [201, 400])
    assert await _scalar(db_env, "SELECT count(*) FROM users WHERE phone_number = :p", p=shared) == 1
    users = await _scalar(db_env, "SELECT count(*) FROM users")
    tenants = await _scalar(db_env, "SELECT count(*) FROM tenants WHERE id <> :s", s=uuid.UUID(int=0))
    assert tenants == users == 1


@pytest.mark.asyncio
async def test_an_unverified_number_is_released_after_24_hours_and_not_before(db_env) -> None:
    from sqlalchemy import text

    from tests.helpers import register_payload

    phone = "+919800099999"

    async def system(sql: str) -> list:
        async with db_env.engine.begin() as c:
            await c.execute(text("SELECT set_config('app.scope','system',true)"))
            result = await c.execute(text(sql))
            return list(result) if result.returns_rows else []

    async def register(email: str) -> None:
        body = register_payload(email=email, tenant_name=email, phone_number=phone)
        assert (await db_env.client.post("/api/v1/auth/register", json=body)).status_code == 201

    async def holder() -> str:
        return (await system(f"SELECT email FROM users WHERE phone_number = '{phone}'"))[0][0]

    await register("squatter@example.com")
    await register("early@example.com")  # too soon: same response, nothing stored
    assert await holder() == "squatter@example.com"
    assert len(await system("SELECT 1 FROM users")) == 1

    await system("UPDATE users SET created_at = now() - interval '25 hours'")
    await register("owner@example.com")
    assert await holder() == "owner@example.com"
    released = await system("SELECT phone_number FROM users WHERE email = 'squatter@example.com'")
    assert released[0][0].startswith("+999")
    assert len(await system("SELECT 1 FROM audit_events WHERE action = 'PHONE_RELEASED'")) == 1

    await system("UPDATE users SET created_at = now() - interval '25 hours', is_phone_verified = true")
    await register("later@example.com")  # a verified number is never taken away
    assert await holder() == "owner@example.com"
