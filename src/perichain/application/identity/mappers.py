from __future__ import annotations

from perichain.application.identity.dto import TenantSummary, UserProfile
from perichain.domain.identity.models import Tenant, User


def to_user_profile(user: User) -> UserProfile:
    """Maps a domain entity to a transport-safe DTO (never exposes password hashes)."""
    return UserProfile(
        user_id=user.id,
        tenant_id=user.tenant_id,
        email=str(user.email),
        full_name=user.full_name,
        role=user.role.value,
        status=user.status.value,
        verification_status=user.verification_status.value,
        phone_number=str(user.phone_number),
        country=user.country,
        can_transact=user.can_transact(),
    )


def to_tenant_summary(tenant: Tenant) -> TenantSummary:
    return TenantSummary(tenant_id=tenant.id, name=tenant.name, status=tenant.status.value)
