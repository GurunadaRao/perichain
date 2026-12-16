"""Phase 0: platform scope is reachable only through a genuine PLATFORM_ADMIN token.

``TenantContextMiddleware`` switches ``app.scope`` to ``platform`` (cross-tenant RLS
access) purely from the signed JWT ``role`` claim. These tests prove the three ways
a caller might try to obtain it, and that the CLI use case really creates an admin.
"""

from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest

from perichain.application.identity.provision_admin import ProvisionPlatformAdminUseCase
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.identity.models import UserRole, UserStatus, UserVerificationStatus
from perichain.infrastructure.bootstrap import AppServices
from tests.helpers import register_payload

AUTH = "/api/v1/auth"
ADMIN_ONLY = f"{AUTH}/admin/tenants"
PASSWORD = "StrongPassword!234"
ADMIN_PASSWORD = "an-admin-passphrase-123"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _provisioner(services: AppServices) -> ProvisionPlatformAdminUseCase:
    return ProvisionPlatformAdminUseCase(
        users=services.user_repository_factory(None),  # type: ignore[arg-type]
        tenants=services.tenant_repository_factory(None),  # type: ignore[arg-type]
        hasher=services.password_hasher,
        audit=services.audit_factory(None),  # type: ignore[arg-type]
    )


async def _provision_admin(services: AppServices, email: str = "root@platform.example"):
    return await _provisioner(services).execute(
        email=email,
        password=ADMIN_PASSWORD,
        full_name="Root Admin",
        phone_number="+919876543210",
    )


async def _farmer_token(client: httpx.AsyncClient) -> str:
    registered = await client.post(f"{AUTH}/register", json=register_payload())
    assert registered.status_code == 201, registered.text
    login = await client.post(
        f"{AUTH}/login", json={"email": "rama@example.com", "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    return str(login.json()["access_token"])


@pytest.mark.asyncio
async def test_provisioned_admin_is_active_verified_and_gets_platform_access(
    client: httpx.AsyncClient, services: AppServices
) -> None:
    admin = await _provision_admin(services)
    assert admin.role is UserRole.PLATFORM_ADMIN
    assert admin.status is UserStatus.ACTIVE
    assert admin.verification_status is UserVerificationStatus.KYC_VERIFIED

    login = await client.post(
        f"{AUTH}/login", json={"email": "root@platform.example", "password": ADMIN_PASSWORD}
    )
    assert login.status_code == 200, login.text
    response = await client.get(ADMIN_ONLY, headers=_bearer(login.json()["access_token"]))
    assert response.status_code == 200
    assert any(t["name"] == "Platform Operations" for t in response.json()["items"])


@pytest.mark.asyncio
async def test_provisioning_rejects_weak_password_and_duplicate_email(
    services: AppServices,
) -> None:
    with pytest.raises(InvariantViolationException):
        await _provisioner(services).execute(
            email="short@platform.example",
            password="too-short",
            full_name="Weak",
            phone_number="+919876543210",
        )
    await _provision_admin(services, email="dup@platform.example")
    with pytest.raises(InvariantViolationException):
        await _provision_admin(services, email="dup@platform.example")


@pytest.mark.asyncio
async def test_platform_admin_cannot_be_self_registered(client: httpx.AsyncClient) -> None:
    response = await client.post(
        f"{AUTH}/register", json=register_payload(role="PLATFORM_ADMIN")
    )
    assert response.status_code in {400, 422}


@pytest.mark.asyncio
async def test_ordinary_token_never_yields_platform_scope(client: httpx.AsyncClient) -> None:
    token = await _farmer_token(client)
    denied = await client.get(ADMIN_ONLY, headers=_bearer(token))
    assert denied.status_code == 403


@pytest.mark.asyncio
async def test_tampered_role_claim_is_rejected(client: httpx.AsyncClient) -> None:
    """Editing the payload of a real token breaks its signature (401, not 200)."""
    header, payload, signature = (await _farmer_token(client)).split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["role"] = UserRole.PLATFORM_ADMIN.value
    forged_payload = (
        base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    )
    response = await client.get(
        ADMIN_ONLY, headers=_bearer(f"{header}.{forged_payload}.{signature}")
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_token_signed_with_foreign_key_is_rejected(
    client: httpx.AsyncClient, services: AppServices
) -> None:
    now = datetime.now(UTC)
    forged = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "tenant_id": str(uuid.uuid4()),
            "role": UserRole.PLATFORM_ADMIN.value,
            "type": "access",
            "jti": uuid.uuid4().hex,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
            "iss": services.settings.JWT_ISSUER,
            "aud": services.settings.JWT_AUDIENCE,
        },
        "attacker-controlled-secret-key-0123456789",
        algorithm="HS256",
    )
    response = await client.get(ADMIN_ONLY, headers=_bearer(forged))
    assert response.status_code == 401
