from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from perichain.api.dependencies.auth import require_permissions, require_roles
from perichain.application.ports.identity import AccessTokenClaims
from perichain.domain.common.exceptions import PermissionDeniedException
from perichain.domain.identity.models import UserRole
from perichain.domain.identity.permissions import Permission, permissions_for_role


def _claims(role: str, permissions: tuple[str, ...] = ()) -> AccessTokenClaims:
    now = datetime.now(timezone.utc)
    return AccessTokenClaims(
        subject=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        role=role,
        token_id=uuid.uuid4().hex,
        expires_at=now + timedelta(minutes=15),
        permissions=permissions,
    )


@pytest.mark.asyncio
async def test_require_roles_allows_permitted_role() -> None:
    verify = require_roles(UserRole.PLATFORM_ADMIN, UserRole.AUDITOR)
    claims = _claims("AUDITOR")
    assert await verify(claims=claims) is claims


@pytest.mark.asyncio
async def test_require_roles_denies_unlisted_role() -> None:
    verify = require_roles(UserRole.PLATFORM_ADMIN)
    with pytest.raises(PermissionDeniedException) as exc_info:
        await verify(claims=_claims("FARMER"))
    assert exc_info.value.code == "PERMISSION_DENIED"


@pytest.mark.asyncio
async def test_require_roles_denies_by_default() -> None:
    """An empty allowlist must never grant access (fail-closed)."""
    verify = require_roles()
    with pytest.raises(PermissionDeniedException):
        await verify(claims=_claims("PLATFORM_ADMIN"))


@pytest.mark.asyncio
async def test_require_permissions_allows_all_required_capabilities() -> None:
    verify = require_permissions(Permission.USERS_READ, Permission.CONTRACTS_WRITE)
    claims = _claims(
        "FARMER", ("USERS_READ", "CONTRACTS_WRITE", "OTP_MANAGE")
    )
    assert await verify(claims=claims) is claims


@pytest.mark.asyncio
async def test_require_permissions_denies_missing_capability() -> None:
    verify = require_permissions(Permission.TENANTS_READ)
    with pytest.raises(PermissionDeniedException) as exc_info:
        await verify(claims=_claims("FARMER", ("USERS_READ",)))
    assert exc_info.value.details[0]["field"] == "permission"


@pytest.mark.asyncio
async def test_require_permissions_denies_by_default() -> None:
    with pytest.raises(PermissionDeniedException):
        await require_permissions()(claims=_claims("PLATFORM_ADMIN", ("TENANTS_READ",)))


@pytest.mark.asyncio
async def test_require_permissions_legacy_token_falls_back_to_role() -> None:
    verify = require_permissions(Permission.TENANTS_READ)
    assert await verify(claims=_claims("AUDITOR")) is not None


def test_unknown_role_has_no_permissions() -> None:
    assert permissions_for_role("UNKNOWN_ROLE") == frozenset()
    assert Permission.TENANTS_READ in permissions_for_role(UserRole.PLATFORM_ADMIN)
