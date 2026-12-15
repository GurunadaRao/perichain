"""Phase 0: every HTTP route is classified, and its access rule is enforced.

The expected table below is deliberately explicit. Adding a route without adding a
row here fails ``test_every_route_is_classified``, so a new endpoint can never ship
with an unconsidered access rule. Later phases extend the table (and add the
onboarding-scope rejection, which ``test_onboarding_token_reaches_only_the_allow_list``
enforces).
"""

from __future__ import annotations

import uuid

import httpx
import pytest
from fastapi import FastAPI

from perichain.application.identity.provision_admin import ProvisionPlatformAdminUseCase
from perichain.infrastructure.bootstrap import AppServices
from tests.helpers import register_payload, unique_phone

V1 = "/api/v1"
PASSWORD = "StrongPassword!234"
ADMIN_PASSWORD = "an-admin-passphrase-123"

PUBLIC = "public"
AUTHENTICATED = "authenticated"  # any valid token; finer rules are permissions on the route
PLATFORM_ADMIN = "platform_admin"  # farmer -> 403, admin -> 200
# Admin-only actions on an id: farmer -> 403, admin passes the gate (404 for an unknown id).
PLATFORM_ADMIN_ACTION = "platform_admin_action"
# Admin-only and PostgreSQL-only: farmer -> 403 here; the admin side is an integration test.
PLATFORM_ADMIN_DB = "platform_admin_db"

ROUTE_ACCESS: dict[tuple[str, str], str] = {
    ("GET", "/healthz"): PUBLIC,
    ("GET", "/readyz"): PUBLIC,
    ("GET", "/metrics"): PUBLIC,
    ("POST", f"{V1}/auth/register"): PUBLIC,
    ("POST", f"{V1}/auth/login"): PUBLIC,
    ("POST", f"{V1}/auth/refresh"): PUBLIC,
    ("POST", f"{V1}/auth/password/forgot"): PUBLIC,
    ("POST", f"{V1}/auth/password/reset"): PUBLIC,
    ("POST", f"{V1}/auth/logout"): AUTHENTICATED,
    ("POST", f"{V1}/auth/logout-all"): AUTHENTICATED,
    ("POST", f"{V1}/auth/otp/send"): AUTHENTICATED,
    ("POST", f"{V1}/auth/otp/verify"): AUTHENTICATED,
    ("GET", f"{V1}/auth/me"): AUTHENTICATED,
    ("GET", f"{V1}/auth/users"): AUTHENTICATED,
    ("GET", f"{V1}/auth/users/{{user_id}}"): AUTHENTICATED,
    ("GET", f"{V1}/auth/admin/tenants"): PLATFORM_ADMIN,
    ("GET", f"{V1}/onboarding/status"): AUTHENTICATED,
    ("POST", f"{V1}/onboarding/contact"): AUTHENTICATED,
    ("POST", f"{V1}/onboarding/designation"): AUTHENTICATED,
    ("GET", f"{V1}/admin/registrations"): PLATFORM_ADMIN,
    ("POST", f"{V1}/admin/registrations/{{application_id}}/approve"): PLATFORM_ADMIN_ACTION,
    ("POST", f"{V1}/admin/registrations/{{application_id}}/reject"): PLATFORM_ADMIN_ACTION,
    ("POST", f"{V1}/admin/businesses/{{tenant_id}}/suspend"): PLATFORM_ADMIN_ACTION,
    ("POST", f"{V1}/admin/businesses/{{tenant_id}}/reinstate"): PLATFORM_ADMIN_ACTION,
    ("POST", f"{V1}/catalog/match-demand"): AUTHENTICATED,
    ("GET", f"{V1}/registry/profile"): AUTHENTICATED,
    ("PUT", f"{V1}/registry/profile"): AUTHENTICATED,
    ("GET", f"{V1}/registry/listings"): AUTHENTICATED,
    ("POST", f"{V1}/registry/listings"): AUTHENTICATED,
    ("POST", f"{V1}/contracts"): AUTHENTICATED,
    ("GET", f"{V1}/contracts"): AUTHENTICATED,
    ("GET", f"{V1}/contracts/{{contract_id}}"): AUTHENTICATED,
    ("GET", f"{V1}/contracts/{{contract_id}}/events"): AUTHENTICATED,
    ("POST", f"{V1}/contracts/{{contract_id}}/offer"): AUTHENTICATED,
    ("POST", f"{V1}/contracts/{{contract_id}}/accept"): AUTHENTICATED,
    ("POST", f"{V1}/contracts/{{contract_id}}/reject"): AUTHENTICATED,
    ("POST", f"{V1}/contracts/{{contract_id}}/cancel"): AUTHENTICATED,
    ("POST", f"{V1}/contracts/{{contract_id}}/counter"): AUTHENTICATED,
    ("GET", f"{V1}/contracts/{{contract_id}}/versions"): AUTHENTICATED,
    ("POST", f"{V1}/contracts/{{contract_id}}/amendments"): AUTHENTICATED,
    ("POST", f"{V1}/contracts/{{contract_id}}/amendments/approve"): AUTHENTICATED,
    ("POST", f"{V1}/contracts/{{contract_id}}/amendments/decline"): AUTHENTICATED,
    ("POST", f"{V1}/contracts/{{contract_id}}/amendments/withdraw"): AUTHENTICATED,
    ("GET", f"{V1}/contracts/{{contract_id}}/compliance"): AUTHENTICATED,
    ("POST", f"{V1}/contracts/{{contract_id}}/settlement"): AUTHENTICATED,
    ("POST", f"{V1}/contracts/{{contract_id}}/shipment"): AUTHENTICATED,
    ("GET", f"{V1}/carriers"): AUTHENTICATED,
    ("GET", f"{V1}/notifications/preferences"): AUTHENTICATED,
    ("PUT", f"{V1}/notifications/preferences"): AUTHENTICATED,
    ("GET", f"{V1}/admin/worker"): PLATFORM_ADMIN_DB,
    ("GET", f"{V1}/admin/notifications/dead"): PLATFORM_ADMIN_DB,
    ("POST", f"{V1}/admin/notifications/dead/{{email_id}}/requeue"): PLATFORM_ADMIN_DB,
    ("GET", f"{V1}/notifications"): AUTHENTICATED,
    ("GET", f"{V1}/notifications/unread-count"): AUTHENTICATED,
    ("POST", f"{V1}/notifications/read"): AUTHENTICATED,
    ("GET", f"{V1}/notifications/pending"): AUTHENTICATED,
    ("GET", f"{V1}/shipments"): AUTHENTICATED,
    ("GET", f"{V1}/shipments/{{shipment_id}}"): AUTHENTICATED,
    ("GET", f"{V1}/shipments/{{shipment_id}}/events"): AUTHENTICATED,
    ("POST", f"{V1}/shipments/{{shipment_id}}/assign"): AUTHENTICATED,
    ("POST", f"{V1}/shipments/{{shipment_id}}/decline"): AUTHENTICATED,
    ("POST", f"{V1}/shipments/{{shipment_id}}/pickup"): AUTHENTICATED,
    ("POST", f"{V1}/shipments/{{shipment_id}}/depart"): AUTHENTICATED,
    ("POST", f"{V1}/shipments/{{shipment_id}}/arrive"): AUTHENTICATED,
    ("POST", f"{V1}/shipments/{{shipment_id}}/deliver"): AUTHENTICATED,
    ("POST", f"{V1}/shipments/{{shipment_id}}/checkpoints"): AUTHENTICATED,
    ("POST", f"{V1}/shipments/{{shipment_id}}/problem"): AUTHENTICATED,
    ("POST", f"{V1}/shipments/{{shipment_id}}/problem/clear"): AUTHENTICATED,
    ("POST", f"{V1}/shipments/{{shipment_id}}/photos"): AUTHENTICATED,
    ("POST", f"{V1}/shipments/{{shipment_id}}/proof"): AUTHENTICATED,
    ("POST", f"{V1}/contracts/{{contract_id}}/dispute"): AUTHENTICATED,
    ("GET", f"{V1}/admin/disputes"): PLATFORM_ADMIN_DB,
    ("POST", f"{V1}/admin/disputes/{{contract_id}}/resolve"): PLATFORM_ADMIN_DB,
}

# Framework-generated documentation routes (closed in staging/production).
DOC_PATHS = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}


def _discovered(app: FastAPI) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for route in app.routes:
        path = getattr(route, "path", "")
        if path in DOC_PATHS:
            continue
        for method in getattr(route, "methods", None) or ():
            if method not in {"HEAD", "OPTIONS"}:
                found.add((method, path))
    return found


def _concrete(path: str) -> str:
    return (
        path.replace("{user_id}", str(uuid.uuid4()))
        .replace("{application_id}", str(uuid.uuid4()))
        .replace("{contract_id}", str(uuid.uuid4()))
        .replace("{tenant_id}", str(uuid.uuid4()))
        .replace("{shipment_id}", str(uuid.uuid4()))
    )


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_every_route_is_classified(app: FastAPI) -> None:
    discovered = _discovered(app)
    assert discovered - ROUTE_ACCESS.keys() == set(), "route(s) with no access rule"
    assert ROUTE_ACCESS.keys() - discovered == set(), "stale rule(s) for removed route(s)"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    sorted(k for k, v in ROUTE_ACCESS.items() if v != PUBLIC),
)
async def test_protected_route_requires_authentication(
    client: httpx.AsyncClient, method: str, path: str
) -> None:
    response = await client.request(method, _concrete(path))
    assert response.status_code == 401, f"{method} {path} answered {response.status_code}"


@pytest.mark.asyncio
async def test_platform_admin_routes_split_by_role(
    client: httpx.AsyncClient, services: AppServices
) -> None:
    await client.post(f"{V1}/auth/register", json=register_payload())
    farmer = await client.post(
        f"{V1}/auth/login", json={"email": "rama@example.com", "password": PASSWORD}
    )
    await ProvisionPlatformAdminUseCase(
        users=services.user_repository_factory(None),  # type: ignore[arg-type]
        tenants=services.tenant_repository_factory(None),  # type: ignore[arg-type]
        hasher=services.password_hasher,
        audit=services.audit_factory(None),  # type: ignore[arg-type]
    ).execute(
        email="root@platform.example",
        password=ADMIN_PASSWORD,
        full_name="Root Admin",
        phone_number=unique_phone(),
    )
    admin = await client.post(
        f"{V1}/auth/login", json={"email": "root@platform.example", "password": ADMIN_PASSWORD}
    )

    for (method, path), rule in ROUTE_ACCESS.items():
        if rule != PLATFORM_ADMIN:
            continue
        denied = await client.request(
            method, _concrete(path), headers=_bearer(farmer.json()["access_token"])
        )
        allowed = await client.request(
            method, _concrete(path), headers=_bearer(admin.json()["access_token"])
        )
        assert denied.status_code == 403, f"{method} {path}: farmer got {denied.status_code}"
        assert allowed.status_code == 200, f"{method} {path}: admin got {allowed.status_code}"

    for (method, path), rule in ROUTE_ACCESS.items():
        if rule != PLATFORM_ADMIN_DB:
            continue
        denied = await client.request(
            method, _concrete(path), json={"outcome": "BREACHED", "note": "not allowed"},
            headers=_bearer(farmer.json()["access_token"]),
        )
        assert denied.status_code == 403, f"{method} {path}: farmer got {denied.status_code}"

    for (method, path), rule in ROUTE_ACCESS.items():
        if rule != PLATFORM_ADMIN_ACTION:
            continue
        denied = await client.request(
            method, _concrete(path), json={"reason": "not allowed"},
            headers=_bearer(farmer.json()["access_token"]),
        )
        passed = await client.request(
            method, _concrete(path), json={"reason": "unknown id"},
            headers=_bearer(admin.json()["access_token"]),
        )
        assert denied.status_code == 403, f"{method} {path}: farmer got {denied.status_code}"
        assert passed.status_code == 404, f"{method} {path}: admin got {passed.status_code}"


ONBOARDING_ALLOWED = (f"{V1}/onboarding/", f"{V1}/auth/otp/", f"{V1}/auth/logout")


@pytest.mark.asyncio
async def test_onboarding_token_reaches_only_the_allow_list(client: httpx.AsyncClient) -> None:
    """A user awaiting approval holds an onboarding token: every business route refuses it."""
    await client.post(f"{V1}/auth/register", json=register_payload())
    login = await client.post(
        f"{V1}/auth/login", json={"email": "rama@example.com", "password": PASSWORD}
    )
    headers = _bearer(login.json()["access_token"])

    for (method, path), rule in sorted(ROUTE_ACCESS.items()):
        if rule == PUBLIC or path.startswith(f"{V1}/auth/logout"):
            continue  # logout would end the session this loop is using
        response = await client.request(method, _concrete(path), headers=headers)
        code = response.json().get("error", {}).get("code")
        if path.startswith(ONBOARDING_ALLOWED):
            assert code != "ONBOARDING_REQUIRED", f"{method} {path} should be reachable"
        else:
            assert response.status_code == 403, f"{method} {path}: {response.status_code}"
            assert code == "ONBOARDING_REQUIRED", f"{method} {path}: {code}"
