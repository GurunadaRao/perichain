"""Phase 0 gate: platform scope behaves correctly under real row-level security.

The unit tests prove that only a genuine PLATFORM_ADMIN token yields platform scope.
This proves the other half against PostgreSQL: that scope really reads across tenants
(and an ordinary tenant token really cannot), using the CLI's provisioning use case.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from perichain.application.common.context import SCOPE_SYSTEM
from perichain.application.identity.provision_admin import ProvisionPlatformAdminUseCase
from perichain.infrastructure.database.engine import apply_rls_context
from perichain.infrastructure.persistence.audit_sinks import SQLAlchemyAuditSink
from perichain.infrastructure.persistence.sqlalchemy_repositories import (
    SQLAlchemyTenantRepository,
    SQLAlchemyUserRepository,
)
from tests.helpers import approve_user_in_db, register_payload, unique_phone

pytestmark = pytest.mark.integration

AUTH = "/api/v1/auth"
FARMER_PASSWORD = "StrongPassword!234"
ADMIN_PASSWORD = "an-admin-passphrase-123"


async def _provision_admin(db_env: Any) -> Any:
    async with db_env.session_factory() as session:
        await apply_rls_context(session, tenant_id=None, scope=SCOPE_SYSTEM)
        admin = await ProvisionPlatformAdminUseCase(
            users=SQLAlchemyUserRepository(session),
            tenants=SQLAlchemyTenantRepository(session),
            hasher=db_env.services.password_hasher,
            audit=SQLAlchemyAuditSink(session),
        ).execute(
            email="root@platform.example",
            password=ADMIN_PASSWORD,
            full_name="Root Admin",
            phone_number=unique_phone(),
        )
        await session.commit()
    return admin


async def _login(client: httpx.AsyncClient, email: str, password: str) -> dict[str, str]:
    response = await client.post(f"{AUTH}/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.mark.asyncio
async def test_platform_scope_reads_across_tenants_and_tenant_scope_does_not(db_env: Any) -> None:
    client: httpx.AsyncClient = db_env.client
    admin = await _provision_admin(db_env)
    registered = await client.post(
        f"{AUTH}/register", json=register_payload(tenant_name="Farm One")
    )
    assert registered.status_code == 201, registered.text
    await approve_user_in_db(db_env, "rama@example.com")

    admin_headers = await _login(client, "root@platform.example", ADMIN_PASSWORD)
    farmer_headers = await _login(client, "rama@example.com", FARMER_PASSWORD)

    # Platform scope: cross-tenant read goes through the real RLS policy.
    listing = await client.get(f"{AUTH}/admin/tenants", headers=admin_headers)
    assert listing.status_code == 200, listing.text
    names = {t["name"] for t in listing.json()["items"]}
    assert {"Platform Operations", "Farm One"} <= names

    # Tenant scope: refused at the route, and RLS hides the admin's row regardless.
    assert (
        await client.get(f"{AUTH}/admin/tenants", headers=farmer_headers)
    ).status_code == 403
    hidden = await client.get(f"{AUTH}/users/{admin.id}", headers=farmer_headers)
    assert hidden.status_code == 404
