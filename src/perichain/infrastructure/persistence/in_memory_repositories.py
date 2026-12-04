from __future__ import annotations

import uuid
from collections import defaultdict

from perichain.application.ports.repositories import ITenantRepository, IUserRepository
from perichain.domain.common.exceptions import RegistrationRejectedException
from perichain.domain.identity.models import Tenant, User
from perichain.domain.identity.value_objects import EmailAddress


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
        self._items[user.tenant_id][user.id] = user
        self._by_email[user.email.value] = user
