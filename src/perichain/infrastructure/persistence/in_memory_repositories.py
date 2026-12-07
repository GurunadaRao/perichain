from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime

from perichain.application.ports.repositories import (
    IBusinessProfileRepository,
    IListingRepository,
    IRegistrationApplicationRepository,
    ITenantRepository,
    IUserRepository,
)
from perichain.domain.common.exceptions import RegistrationRejectedException
from perichain.domain.identity.models import Tenant, User, UserStatus
from perichain.domain.identity.registration import OnboardingStep, RegistrationApplication
from perichain.domain.identity.value_objects import EmailAddress, PhoneNumber
from perichain.domain.registry.listing import Listing
from perichain.domain.registry.profile import BusinessProfile


class InMemoryTenantRepository(ITenantRepository):
    """Behaviorally equivalent repository double (LSP) for pure unit tests."""

    def __init__(self) -> None:
        self._items: dict[uuid.UUID, Tenant] = {}

    async def get_by_id(self, tenant_id: uuid.UUID) -> Tenant | None:
        return self._items.get(tenant_id)

    async def list_all(self, *, limit: int, offset: int) -> list[Tenant]:
        return list(self._items.values())[offset : offset + limit]

    async def count_all(self) -> int:
        return len(self._items)

    async def save(self, tenant: Tenant) -> None:
        self._items[tenant.id] = tenant


class InMemoryUserRepository(IUserRepository):
    """In-memory user store with the same tenant-scoping contract as production."""

    def __init__(self) -> None:
        self._items: dict[uuid.UUID, dict[uuid.UUID, User]] = defaultdict(dict)
        self._by_email: dict[str, User] = {}

    async def get_by_id(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> User | None:
        user = self._items.get(tenant_id, {}).get(user_id)
        # Defense in depth: never return a user outside the requested tenant.
        return user if user is not None and user.tenant_id == tenant_id else None

    async def get_by_email(self, email: EmailAddress) -> User | None:
        return self._by_email.get(email.value)

    async def email_exists(self, email: EmailAddress) -> bool:
        return email.value in self._by_email

    async def phone_exists(
        self, phone: PhoneNumber, *, excluding_user_id: uuid.UUID | None = None
    ) -> bool:
        return any(
            u.phone_number == phone and u.id != excluding_user_id for u in self._by_email.values()
        )

    async def stale_phone_claim(self, phone: PhoneNumber, *, created_before: datetime) -> User | None:
        for u in self._by_email.values():
            if (
                u.phone_number == phone
                and not u.is_phone_verified
                and u.status is UserStatus.PENDING_VERIFICATION
                and u.created_at < created_before
            ):
                return u
        return None

    async def list_for_tenant(self, tenant_id: uuid.UUID, *, limit: int, offset: int) -> list[User]:
        return list(self._items.get(tenant_id, {}).values())[offset : offset + limit]

    async def count_for_tenant(self, tenant_id: uuid.UUID) -> int:
        return len(self._items.get(tenant_id, {}))

    async def save(self, user: User) -> None:
        previous = self._by_email.get(user.email.value)
        if previous is not None and previous.id != user.id:
            # Translate storage-level conflicts into the domain's non-enumerable
            # rejection so callers never receive a raw 500 on a race condition.
            raise RegistrationRejectedException()
        if any(
            u.phone_number == user.phone_number and u.id != user.id for u in self._by_email.values()
        ):
            raise RegistrationRejectedException()  # same outcome as the DB unique constraint
        self._items[user.tenant_id][user.id] = user
        self._by_email[user.email.value] = user


class InMemoryRegistrationApplicationRepository(IRegistrationApplicationRepository):
    """Wiring double for the dependency-free app. Behaviour is verified against Postgres
    (tests/integration), not against this class."""

    def __init__(self) -> None:
        self._by_user: dict[tuple[uuid.UUID, uuid.UUID], RegistrationApplication] = {}

    async def get_for_user(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID
    ) -> RegistrationApplication | None:
        return self._by_user.get((tenant_id, user_id))

    async def get_by_id(self, application_id: uuid.UUID) -> RegistrationApplication | None:
        return next((a for a in self._by_user.values() if a.id == application_id), None)

    async def list_submitted(
        self, *, limit: int, offset: int
    ) -> tuple[list[RegistrationApplication], int]:
        rows = sorted(
            (a for a in self._by_user.values() if a.step is OnboardingStep.SUBMITTED),
            key=lambda a: a.updated_at,
        )
        return rows[offset : offset + limit], len(rows)

    async def save(self, application: RegistrationApplication) -> None:
        self._by_user[(application.tenant_id, application.user_id)] = application


class InMemoryBusinessProfileRepository(IBusinessProfileRepository):
    """Wiring double; behaviour is verified against PostgreSQL."""

    def __init__(self) -> None:
        self._by_tenant: dict[uuid.UUID, BusinessProfile] = {}

    async def get_for_tenant(self, tenant_id: uuid.UUID) -> BusinessProfile | None:
        return self._by_tenant.get(tenant_id)

    async def save(self, profile: BusinessProfile) -> None:
        self._by_tenant[profile.tenant_id] = profile


class InMemoryListingRepository(IListingRepository):
    def __init__(self) -> None:
        self._items: dict[tuple[uuid.UUID, str], Listing] = {}

    async def list_for_tenant(self, tenant_id: uuid.UUID) -> list[Listing]:
        return sorted(
            (v for (t, _), v in self._items.items() if t == tenant_id),
            key=lambda item: item.product_category,
        )

    async def get_by_category(self, tenant_id: uuid.UUID, category: str) -> Listing | None:
        return self._items.get((tenant_id, category))

    async def save(self, listing: Listing) -> None:
        self._items[(listing.tenant_id, listing.product_category)] = listing
