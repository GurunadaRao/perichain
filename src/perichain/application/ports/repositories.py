from __future__ import annotations

import uuid
from typing import Protocol

from perichain.domain.contracts.aggregate import Contract
from perichain.domain.contracts.network_post import NetworkPost
from perichain.domain.contracts.state_machine import ContractState
from perichain.domain.identity.models import Tenant, User
from perichain.domain.identity.value_objects import EmailAddress


class ITenantReader(Protocol):
    async def get_by_id(self, tenant_id: uuid.UUID) -> Tenant | None: ...

    async def list_all(self, *, limit: int, offset: int) -> list[Tenant]: ...

    async def count_all(self) -> int: ...


class ITenantWriter(Protocol):
    async def save(self, tenant: Tenant) -> None: ...


class ITenantRepository(ITenantReader, ITenantWriter, Protocol):
    """Port for tenant persistence."""


class IUserReader(Protocol):
    """Read side of user persistence — every method is tenant-aware."""

    async def get_by_id(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> User | None: ...

    async def get_by_email(self, email: EmailAddress) -> User | None:
        """Global lookup used only for login; emails are unique across all tenants."""
        ...

    async def email_exists(self, email: EmailAddress) -> bool: ...

    async def list_for_tenant(self, tenant_id: uuid.UUID, *, limit: int, offset: int) -> list[User]: ...

    async def count_for_tenant(self, tenant_id: uuid.UUID) -> int: ...


class IUserWriter(Protocol):
    async def save(self, user: User) -> None: ...


class IUserRepository(IUserReader, IUserWriter, Protocol):
    """Port for user persistence with mandatory tenant isolation."""


class IContractWriter(Protocol):
    async def save(self, contract: Contract) -> None: ...


class IContractReader(Protocol):
    """Read side; every query is scoped to the authenticated tenant."""

    async def get_by_id(self, tenant_id: uuid.UUID, contract_id: uuid.UUID) -> Contract | None: ...

    async def get_for_update(self, tenant_id: uuid.UUID, contract_id: uuid.UUID) -> Contract | None:
        """Locks the aggregate row for the duration of the current transaction."""
        ...

    async def list_for_participant(
        self,
        tenant_id: uuid.UUID,
        participant_id: uuid.UUID,
        *,
        limit: int,
        offset: int,
        state: ContractState | None = None,
    ) -> list[Contract]: ...

    async def count_for_participant(
        self,
        tenant_id: uuid.UUID,
        participant_id: uuid.UUID,
        *,
        state: ContractState | None = None,
    ) -> int: ...


class IContractRepository(IContractReader, IContractWriter, Protocol):
    """Port for supply contract management with mandatory tenant scoping."""


class INetworkPostWriter(Protocol):
    async def save(self, post: NetworkPost) -> None: ...


class INetworkPostReader(Protocol):
    async def get_by_id(self, tenant_id: uuid.UUID, post_id: uuid.UUID) -> NetworkPost | None: ...

    async def list_feed(
        self, *, tenant_id: uuid.UUID, limit: int, offset: int
    ) -> list[NetworkPost]:
        """Own-tenant posts plus public NETWORK projections from other tenants."""

    async def count_feed(self, *, tenant_id: uuid.UUID) -> int:
        """Count of rows visible in the feed (same predicate as list_feed)."""


class INetworkPostRepository(INetworkPostReader, INetworkPostWriter, Protocol):
    """Port for portfolio posts; cross-tenant reads are redacted by the use case."""
