from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, Request

from perichain.api.dependencies.container import IdentityUseCases, get_identity_use_cases
from perichain.application.identity.dto import UserProfile
from perichain.application.ports.identity import AccessTokenClaims
from perichain.domain.common.exceptions import (
    InvalidCredentialsException,
    PermissionDeniedException,
)
from perichain.domain.identity.models import UserRole
from perichain.domain.identity.permissions import Permission, permissions_for_role


def get_current_claims(request: Request) -> AccessTokenClaims:
    """Returns claims verified by TenantContextMiddleware (never trusts raw headers)."""
    claims = getattr(request.state, "claims", None)
    if claims is None:
        raise InvalidCredentialsException()
    return claims


async def get_current_user(
    claims: AccessTokenClaims = Depends(get_current_claims),
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> UserProfile:
    """Loads the authenticated user strictly within the tenant from the token."""
    return await use_cases.get_profile.execute(tenant_id=claims.tenant_id, user_id=claims.subject)


def require_roles(*allowed_roles: UserRole) -> Callable[..., AccessTokenClaims]:
    """Coarse role gate kept for backward compatibility — deny by default."""

    async def _verify(claims: AccessTokenClaims = Depends(get_current_claims)) -> AccessTokenClaims:
        permitted = {role.value for role in allowed_roles}
        if claims.role not in permitted:
            raise PermissionDeniedException(required_role=",".join(sorted(permitted)) or "none")
        return claims

    return _verify


def _effective_permissions(claims: AccessTokenClaims) -> frozenset[str]:
    """Uses the token permission snapshot, falling back to a strict role lookup."""
    if claims.permissions:
        return frozenset(claims.permissions)
    return frozenset(permission.value for permission in permissions_for_role(claims.role))


def require_permissions(*required: Permission | str) -> Callable[..., AccessTokenClaims]:
    """Fine-grained RBAC dependency factory — deny by default.

    Every requested permission must be present. An empty allowlist can never grant
    access, matching the fail-closed behavior of ``require_roles``.
    """

    required_values = frozenset(
        permission.value if isinstance(permission, Permission) else str(permission)
        for permission in required
    )

    async def _verify(claims: AccessTokenClaims = Depends(get_current_claims)) -> AccessTokenClaims:
        if not required_values or not required_values.issubset(_effective_permissions(claims)):
            raise PermissionDeniedException(
                required_permission=",".join(sorted(required_values)) or "none"
            )
        return claims

    return _verify
