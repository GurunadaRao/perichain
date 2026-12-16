from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from perichain.domain.catalog.models import CounterpartyCandidate
from perichain.domain.contracts.aggregate import Contract
from perichain.domain.contracts.events import ContractEvent, EventHead
from perichain.domain.contracts.network_post import NetworkPost
from perichain.domain.contracts.state_machine import ContractState
from perichain.domain.contracts.terms import ContractVersion
from perichain.domain.identity.models import Tenant, User
from perichain.domain.identity.registration import RegistrationApplication
from perichain.domain.identity.value_objects import EmailAddress, PhoneNumber
from perichain.domain.registry.listing import Listing
from perichain.domain.registry.profile import BusinessProfile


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

    async def phone_exists(self, phone: PhoneNumber, *, excluding_user_id: uuid.UUID | None = None) -> bool:
        """Global check (like ``email_exists``); needs system scope to see every tenant."""
        ...

    async def stale_phone_claim(self, phone: PhoneNumber, *, created_before: datetime) -> User | None:
        """A still-pending account that holds ``phone``, never verified it and is old enough
        to lose it. Global, so it needs system scope."""
        ...

    async def list_for_tenant(self, tenant_id: uuid.UUID, *, limit: int, offset: int) -> list[User]: ...

    async def count_for_tenant(self, tenant_id: uuid.UUID) -> int: ...


class IUserWriter(Protocol):
    async def save(self, user: User) -> None: ...


class IUserRepository(IUserReader, IUserWriter, Protocol):
    """Port for user persistence with mandatory tenant isolation."""


class IRegistrationApplicationRepository(Protocol):
    """One onboarding application per user, tenant-scoped like every other table."""

    async def get_for_user(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID
    ) -> RegistrationApplication | None: ...

    async def save(self, application: RegistrationApplication) -> None: ...

    # Review queue: platform scope only (RLS hides other tenants' rows from anyone else).
    async def get_by_id(self, application_id: uuid.UUID) -> RegistrationApplication | None: ...

    async def list_submitted(
        self, *, limit: int, offset: int
    ) -> tuple[list[RegistrationApplication], int]: ...


class IBusinessProfileRepository(Protocol):
    async def get_for_tenant(self, tenant_id: uuid.UUID) -> BusinessProfile | None: ...

    async def save(self, profile: BusinessProfile) -> None: ...


class IListingRepository(Protocol):
    """Tenant-private stock; one listing per product category."""

    async def list_for_tenant(self, tenant_id: uuid.UUID) -> list[Listing]: ...

    async def get_by_category(self, tenant_id: uuid.UUID, category: str) -> Listing | None: ...

    async def save(self, listing: Listing) -> None: ...


class ICandidateProjection(Protocol):
    """Write side of the public search projection (one tenant's rows at a time)."""

    async def replace_for_tenant(
        self, tenant_id: uuid.UUID, candidates: Sequence[CounterpartyCandidate]
    ) -> None: ...


class IContractWriter(Protocol):
    async def save(self, contract: Contract) -> None: ...


class IContractReader(Protocol):
    """Read side. There is no tenant argument on purpose: row-level security returns only
    contracts the current tenant is a party to, and a stranger's id reads as "not found"."""

    async def get_for_participant(self, contract_id: uuid.UUID) -> Contract | None: ...

    async def get_for_update_participant(self, contract_id: uuid.UUID) -> Contract | None:
        """Locks the contract row for the transaction; ``None`` if absent or not ours."""
        ...

    async def list_for_participant(
        self, *, limit: int, offset: int, state: ContractState | None = None
    ) -> list[Contract]: ...

    async def count_for_participant(self, *, state: ContractState | None = None) -> int: ...

    async def list_held_by_seller(self) -> list[Contract]:
        """The current tenant's sales that still hold stock (not yet shipped or closed)."""
        ...

    async def list_disputed(self, *, limit: int, offset: int) -> list[Contract]: ...

    async def list_versions(self, contract_id: uuid.UUID) -> list[ContractVersion]:
        """Every version of one contract, oldest first."""
        ...


class IContractRepository(IContractReader, IContractWriter, Protocol):
    """Port for supply contracts shared by two tenants."""


class IContractEventLog(Protocol):
    """Per-contract hash chain. Append-only; both parties can read it."""

    async def head(self, contract_id: uuid.UUID) -> EventHead:
        """Current end of the chain. Call only while holding the contract row lock."""
        ...

    async def append(self, event: ContractEvent) -> None: ...

    async def list_for_contract(self, contract_id: uuid.UUID) -> list[ContractEvent]:
        """Ordered by ``seq``."""
        ...


@dataclass(frozen=True, slots=True)
class PublicBusiness:
    """What any tenant may know about another verified business."""

    tenant_id: uuid.UUID
    profile_id: uuid.UUID
    legal_name: str


class IPublicDirectory(Protocol):
    """Reads the public search projection only (never a tenant-private table)."""

    async def find_by_profile(self, profile_id: uuid.UUID) -> PublicBusiness | None: ...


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
