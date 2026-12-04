"""End-to-end auth lifecycle against the real ASGI app, PostgreSQL and Redis."""

from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import update

from perichain.application.common.context import SCOPE_SYSTEM, bind_request_context, restore_request_context
from perichain.infrastructure.database.engine import apply_rls_context
from perichain.infrastructure.database.models import UserModel
from tests.helpers import register_payload

PREFIX = "/api/v1/auth"
PASSWORD = "StrongPassword!234"


async def _register(client: httpx.AsyncClient, *, email: str, tenant: str) -> dict[str, object]:
    response = await client.post(
        f"{PREFIX}/register", json=register_payload(email=email, tenant_name=tenant)
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _login(client: httpx.AsyncClient, *, email: str) -> dict[str, object]:
    response = await client.post(
        f"{PREFIX}/login", json={"email": email, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _auth(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_full_auth_lifecycle_rbac_and_tenant_isolation(db_env) -> None:
    client: httpx.AsyncClient = db_env.client

    registered = await _register(client, email="e2e@example.com", tenant="E2E Farmers FPO")
    assert registered["status"] == "PENDING_VERIFICATION"

    login = await _login(client, email="e2e@example.com")
    access_token = str(login["access_token"])
    headers = _auth(access_token)

    me = await client.get(f"{PREFIX}/me", headers=headers)
    assert me.status_code == 200, me.text

    sent = await client.post(f"{PREFIX}/otp/send", json={"channel": "PHONE"}, headers=headers)
    assert sent.status_code == 200, sent.text
    challenge = sent.json()
    code = challenge["dev_code"]
    assert code and len(code) == 6
    assert "hashed_code" not in sent.text

    verified = await client.post(
        f"{PREFIX}/otp/verify",
        json={"challenge_id": challenge["challenge_id"], "code": code},
        headers=headers,
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["status"] == "ACTIVE"
    # Phone verification activates the account but is not enough to transact:
    # the email channel must be verified independently.
    assert verified.json()["can_transact"] is False

    email_sent = await client.post(f"{PREFIX}/otp/send", json={"channel": "EMAIL"}, headers=headers)
    assert email_sent.status_code == 200, email_sent.text
    email_challenge = email_sent.json()
    email_code = email_challenge["dev_code"]
    assert email_code and len(email_code) == 6

    email_verified = await client.post(
        f"{PREFIX}/otp/verify",
        json={"challenge_id": email_challenge["challenge_id"], "code": email_code},
        headers=headers,
    )
    assert email_verified.status_code == 200, email_verified.text
    assert email_verified.json()["status"] == "ACTIVE"
    assert email_verified.json()["can_transact"] is True

    users = await client.get(f"{PREFIX}/users", headers=headers)
    assert users.status_code == 200, users.text
    assert users.json()["total_count"] == 1
    assert all(user["tenant_id"] == registered["tenant_id"] for user in users.json()["items"])

    other = await _register(client, email="other-e2e@example.com", tenant="Other FPO")
    cross_tenant = await client.get(
        f"{PREFIX}/users/{other['user_id']}", headers=headers
    )
    assert cross_tenant.status_code == 404
    assert cross_tenant.json()["error"]["code"] == "ENTITY_NOT_FOUND"

    denied = await client.get(f"{PREFIX}/admin/tenants", headers=headers)
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "PERMISSION_DENIED"

    rotated = await client.post(
        f"{PREFIX}/refresh", json={"refresh_token": login["refresh_token"]}
    )
    assert rotated.status_code == 200, rotated.text
    replay = await client.post(
        f"{PREFIX}/refresh", json={"refresh_token": login["refresh_token"]}
    )
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "TOKEN_REVOKED"

    logout = await client.post(
        f"{PREFIX}/logout",
        json={"refresh_token": rotated.json()["refresh_token"]},
        headers=headers,
    )
    assert logout.status_code == 204
    revoked_profile = await client.get(f"{PREFIX}/me", headers=headers)
    assert revoked_profile.status_code == 401
    assert revoked_profile.json()["error"]["code"] == "TOKEN_REVOKED"

    # Privileged roles are provisioned, never accepted from public registration.
    admin_seed = await _register(client, email="admin-e2e@example.com", tenant="Platform Ops")
    tokens = bind_request_context(correlation_id="seed-admin", scope=SCOPE_SYSTEM)
    try:
        async with db_env.session_factory() as session:
            await apply_rls_context(session, tenant_id=None, scope=SCOPE_SYSTEM)
            await session.execute(
                update(UserModel)
                .where(UserModel.id == uuid.UUID(str(admin_seed["user_id"])))
                .values(role="PLATFORM_ADMIN")
            )
            await session.commit()
    finally:
        restore_request_context(tokens)

    admin_login = await _login(client, email="admin-e2e@example.com")
    allowed = await client.get(
        f"{PREFIX}/admin/tenants", headers=_auth(str(admin_login["access_token"]))
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["total_count"] >= 3
