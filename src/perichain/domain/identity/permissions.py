from __future__ import annotations

from enum import Enum
from typing import Mapping

from perichain.domain.identity.models import UserRole


class Permission(str, Enum):
    """Fine-grained capabilities checked at the API boundary."""

    PROFILE_READ = "PROFILE_READ"
    USERS_READ = "USERS_READ"
    USERS_MANAGE = "USERS_MANAGE"
    TENANTS_READ = "TENANTS_READ"
    TENANTS_MANAGE = "TENANTS_MANAGE"
    AUDIT_READ = "AUDIT_READ"
    OTP_MANAGE = "OTP_MANAGE"
    CONTRACTS_READ = "CONTRACTS_READ"
    CONTRACTS_WRITE = "CONTRACTS_WRITE"
    MATCH_EXECUTE = "MATCH_EXECUTE"


_TENANT_MEMBER_PERMISSIONS: frozenset[Permission] = frozenset(
    {
        Permission.PROFILE_READ,
        Permission.USERS_READ,
        Permission.OTP_MANAGE,
        Permission.CONTRACTS_READ,
        Permission.CONTRACTS_WRITE,
        Permission.MATCH_EXECUTE,
    }
)

ROLE_PERMISSIONS: Mapping[UserRole, frozenset[Permission]] = {
    UserRole.PLATFORM_ADMIN: frozenset(Permission),
    UserRole.AUDITOR: frozenset(
        {
            Permission.PROFILE_READ,
            Permission.USERS_READ,
            Permission.TENANTS_READ,
            Permission.AUDIT_READ,
            Permission.MATCH_EXECUTE,
        }
    ),
    UserRole.FARMER: _TENANT_MEMBER_PERMISSIONS,
    UserRole.MANUFACTURER: _TENANT_MEMBER_PERMISSIONS,
    UserRole.DISTRIBUTOR: _TENANT_MEMBER_PERMISSIONS,
    UserRole.RETAILER: _TENANT_MEMBER_PERMISSIONS,
    UserRole.LOGISTICS_PROVIDER: _TENANT_MEMBER_PERMISSIONS,
    UserRole.SYSTEM_SERVICE: frozenset({Permission.PROFILE_READ, Permission.USERS_READ}),
}


def permissions_for_role(role: UserRole | str) -> frozenset[Permission]:
    """Returns capabilities for a role. Unknown roles receive no permissions."""
    try:
        normalized = role if isinstance(role, UserRole) else UserRole(str(role))
    except ValueError:
        return frozenset()
    return ROLE_PERMISSIONS.get(normalized, frozenset())
