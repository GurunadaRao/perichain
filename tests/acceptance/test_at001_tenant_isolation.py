"""AT-001: Identity, verification and tenant isolation (Phase 1).

Every scenario drives the real ASGI application through httpx. Adapters are
in-memory only (see tests/conftest.py) — no database, Redis or network required.
"""

from __future__ import annotations

import httpx
import pytest

from perichain.domain.identity.models import Tenant, User, UserRole
from perichain.domain.identity.value_objects import EmailAddress, PhoneNumber
from perichain.infrastructure.bootstrap import AppServices
from tests.helpers import approve_user, register_payload

PREFIX = "/api/v1/auth"
PASSWORD = "StrongPassword!234"


async def _register(
    client: httpx.AsyncClient, *, email: str, tenant: str, role: str = "FARMER"
) -> dict[str, object]:
    response = await client.post(
        f"{PREFIX}/register",
        json=register_payload(email=email, tenant_name=tenant, role=role),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _login(client: httpx.AsyncClient, *, email: str) -> dict[str, object]:
    response = await client.post(
        f"{PREFIX}/login", json={"email": email, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_two_tenants_login_and_cross_tenant_lookup_is_not_found(
    client: httpx.AsyncClient, services: AppServices
) -> None:
    tenant_a = await _register(client, email="alice@farm-a.example", tenant="Farm A")
    tenant_b = await _register(client, email="bob@farm-b.example", tenant="Farm B")
    # Registration leaves users pending; business routes need an approved account.
    await approve_user(services, "alice@farm-a.example")
    await approve_user(services, "bob@farm-b.example")

    assert tenant_a["tenant_id"] != tenant_b["tenant_id"]

    login_a = await _login(client, email=str(tenant_a["email"]))
    login_b = await _login(client, email=str(tenant_b["email"]))

    me_a = await client.get(f"{PREFIX}/me", headers=_auth(str(login_a["access_token"])))
    me_b = await client.get(f"{PREFIX}/me", headers=_auth(str(login_b["access_token"])))
    assert me_a.status_code == 200
    assert me_b.status_code == 200
    assert me_a.json()["tenant_id"] == tenant_a["tenant_id"]
    assert me_a.json()["user_id"] == tenant_a["user_id"]
    assert me_b.json()["tenant_id"] == tenant_b["tenant_id"]

    # Tenant A cannot read Tenant B's user by id — no existence/metadata leak.
    cross = await client.get(
        f"{PREFIX}/users/{tenant_b['user_id']}",
        headers=_auth(str(login_a["access_token"])),
    )
    assert cross.status_code == 404
    assert cross.json()["error"]["code"] == "ENTITY_NOT_FOUND"

    # Same-tenant lookup still succeeds.
    own = await client.get(
        f"{PREFIX}/users/{tenant_a['user_id']}",
        headers=_auth(str(login_a["access_token"])),
    )
    assert own.status_code == 200
    assert own.json()["email"] == tenant_a["email"]


@pytest.mark.asyncio
async def test_unauthenticated_request_is_rejected(client: httpx.AsyncClient) -> None:
    response = await client.get(f"{PREFIX}/me")
    assert response.status_code == 401
    body = response.json()["error"]
    assert body["code"] == "UNAUTHENTICATED"
    assert body["correlation_id"]
    assert body["timestamp"]


@pytest.mark.asyncio
async def test_rbac_denies_non_admin_and_allows_provisioned_admin(
    client: httpx.AsyncClient, services: AppServices
) -> None:
    farmer = await _register(client, email="rbac-farmer@example.com", tenant="RBAC Farm")
    await approve_user(services, "rbac-farmer@example.com")
    farmer_login = await _login(client, email=str(farmer["email"]))

    denied = await client.get(
        f"{PREFIX}/admin/tenants", headers=_auth(str(farmer_login["access_token"]))
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "PERMISSION_DENIED"

    # Privileged roles are provisioned, never self-registered: seed an admin
    # directly through the repository port, then authenticate normally.
    tenants = services.tenant_repository_factory(None)  # type: ignore[arg-type]
    users = services.user_repository_factory(None)  # type: ignore[arg-type]
    tenant = Tenant(name="Platform Operations")
    await tenants.save(tenant)
    admin = User(
        tenant_id=tenant.id,
        email=EmailAddress("admin@platform.example"),
        hashed_password=services.password_hasher.hash(PASSWORD),
        full_name="Platform Admin",
        phone_number=PhoneNumber("+919876543210"),
        country="IN",
        role=UserRole.PLATFORM_ADMIN,
    )
    admin.activate()
    await users.save(admin)

    admin_login = await _login(client, email="admin@platform.example")
    allowed = await client.get(
        f"{PREFIX}/admin/tenants", headers=_auth(str(admin_login["access_token"]))
    )
    assert allowed.status_code == 200
    assert allowed.json()["total_count"] >= 1
    assert any(t["name"] == "Platform Operations" for t in allowed.json()["items"])


@pytest.mark.asyncio
async def test_otp_verification_and_five_attempt_lock(client: httpx.AsyncClient) -> None:
    registered = await _register(client, email="otp@example.com", tenant="OTP Farm")
    login = await _login(client, email=str(registered["email"]))
    headers = _auth(str(login["access_token"]))

    sent = await client.post(f"{PREFIX}/otp/send", json={"channel": "PHONE"}, headers=headers)
    assert sent.status_code == 200
    phone_challenge = sent.json()
    code = phone_challenge["dev_code"]
    assert code and len(code) == 6

    verified = await client.post(
        f"{PREFIX}/otp/verify",
        json={"challenge_id": phone_challenge["challenge_id"], "code": code},
        headers=headers,
    )
    assert verified.status_code == 200
    assert verified.json()["verification_status"] == "PHONE_VERIFIED"

    # A different channel has an independent resend-cooldown scope.
    sent_again = await client.post(
        f"{PREFIX}/otp/send", json={"channel": "EMAIL"}, headers=headers
    )
    assert sent_again.status_code == 200
    email_challenge = sent_again.json()

    wrong = "000000" if email_challenge["dev_code"] != "000000" else "111111"
    statuses = []
    for _ in range(5):
        response = await client.post(
            f"{PREFIX}/otp/verify",
            json={"challenge_id": email_challenge["challenge_id"], "code": wrong},
            headers=headers,
        )
        statuses.append(response.status_code)
    assert statuses == [400, 400, 400, 400, 429]


@pytest.mark.asyncio
async def test_refresh_rotation_and_replay_revokes_family(client: httpx.AsyncClient) -> None:
    registered = await _register(client, email="refresh@example.com", tenant="Refresh Farm")
    login = await _login(client, email=str(registered["email"]))
    first_refresh = str(login["refresh_token"])

    rotated = await client.post(f"{PREFIX}/refresh", json={"refresh_token": first_refresh})
    assert rotated.status_code == 200
    second_refresh = str(rotated.json()["refresh_token"])
    assert second_refresh != first_refresh

    # Replaying the consumed token is rejected and revokes the whole family.
    replay = await client.post(f"{PREFIX}/refresh", json={"refresh_token": first_refresh})
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "TOKEN_REVOKED"

    revoked = await client.post(f"{PREFIX}/refresh", json={"refresh_token": second_refresh})
    assert revoked.status_code == 401


@pytest.mark.asyncio
async def test_logout_revokes_access_token(client: httpx.AsyncClient) -> None:
    registered = await _register(client, email="logout@example.com", tenant="Logout Farm")
    login = await _login(client, email=str(registered["email"]))
    headers = _auth(str(login["access_token"]))

    response = await client.post(
        f"{PREFIX}/logout", json={"refresh_token": login["refresh_token"]}, headers=headers
    )
    assert response.status_code == 204
    assert response.content == b""

    after = await client.get(f"{PREFIX}/me", headers=headers)
    assert after.status_code == 401
    assert after.json()["error"]["code"] == "TOKEN_REVOKED"


@pytest.mark.asyncio
async def test_validation_errors_and_correlation_id_use_standard_envelope(
    client: httpx.AsyncClient,
) -> None:
    invalid = await client.post(
        f"{PREFIX}/register", json={"email": "not-an-email", "password": "short"}
    )
    assert invalid.status_code == 422
    error = invalid.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["correlation_id"]
    assert error["details"]
    assert all("issue" in detail for detail in error["details"])

    health = await client.get("/healthz", headers={"X-Correlation-ID": "test-corr-123"})
    assert health.status_code == 200
    assert health.headers["X-Correlation-ID"] == "test-corr-123"
