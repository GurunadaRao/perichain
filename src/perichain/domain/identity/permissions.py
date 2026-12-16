from __future__ import annotations

from collections.abc import Mapping
from enum import Enum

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
    ONBOARDING_SUBMIT = "ONBOARDING_SUBMIT"
    REGISTRY_MANAGE = "REGISTRY_MANAGE"  # own business profile and location
    LISTINGS_MANAGE = "LISTINGS_MANAGE"  # own stock
    SHIPMENTS_READ = "SHIPMENTS_READ"
    SHIPMENTS_WRITE = "SHIPMENTS_WRITE"
    NOTIFICATIONS_MANAGE = "NOTIFICATIONS_MANAGE"  # own inbox: read it, mark it read
    REGISTRATION_REVIEW = "REGISTRATION_REVIEW"  # PLATFORM_ADMIN only (holds every permission)
    DISPUTE_RESOLVE = "DISPUTE_RESOLVE"  # PLATFORM_ADMIN only
    WORKER_MANAGE = "WORKER_MANAGE"  # PLATFORM_ADMIN only: worker status and dead letters


#: All a not-yet-approved user's token carries: verify contacts and complete onboarding.
ONBOARDING_PERMISSIONS: frozenset[Permission] = frozenset(
    {Permission.OTP_MANAGE, Permission.ONBOARDING_SUBMIT}
)

_TENANT_MEMBER_PERMISSIONS: frozenset[Permission] = frozenset(
    {
        Permission.ONBOARDING_SUBMIT,
        Permission.PROFILE_READ,
        Permission.USERS_READ,
        Permission.OTP_MANAGE,
        Permission.CONTRACTS_READ,
        Permission.CONTRACTS_WRITE,
        Permission.MATCH_EXECUTE,
        Permission.REGISTRY_MANAGE,
        Permission.LISTINGS_MANAGE,
        Permission.SHIPMENTS_READ,
        Permission.SHIPMENTS_WRITE,
        Permission.NOTIFICATIONS_MANAGE,
    }
)

#: A logistics provider moves goods; it does not trade them.
_CARRIER_PERMISSIONS: frozenset[Permission] = _TENANT_MEMBER_PERMISSIONS - {
    Permission.CONTRACTS_READ,
    Permission.CONTRACTS_WRITE,
    Permission.MATCH_EXECUTE,
    Permission.LISTINGS_MANAGE,
}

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
    UserRole.LOGISTICS_PROVIDER: _CARRIER_PERMISSIONS,
    UserRole.SYSTEM_SERVICE: frozenset({Permission.PROFILE_READ, Permission.USERS_READ}),
}


def permissions_for_role(role: UserRole | str) -> frozenset[Permission]:
    """Returns capabilities for a role. Unknown roles receive no permissions."""
    try:
        normalized = role if isinstance(role, UserRole) else UserRole(str(role))
    except ValueError:
        return frozenset()
    return ROLE_PERMISSIONS.get(normalized, frozenset())
