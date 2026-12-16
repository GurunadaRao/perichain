from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from perichain.domain.contracts.events import EventHead
from perichain.domain.registry.profile import BusinessProfile
from perichain.domain.shipments.shipment import DeliveryProof, Shipment, ShipmentEvent


class IShipmentRepository(Protocol):
    """Shipments, their event chains and proofs. Row-level security decides who sees what:
    there is no tenant argument, and a stranger's id reads as "not found"."""

    async def get(self, shipment_id: uuid.UUID, *, lock: bool = False) -> Shipment | None: ...

    async def get_by_contract(self, contract_id: uuid.UUID, *, lock: bool = False) -> Shipment | None: ...

    async def list_mine(self, *, limit: int, offset: int) -> list[Shipment]: ...

    async def count_mine(self) -> int: ...

    async def list_delivered_before(self, cutoff: datetime) -> list[Shipment]:
        """Delivered, still open, and the current tenant is the buyer or the seller."""
        ...

    async def save(self, shipment: Shipment) -> None: ...

    async def head(self, shipment_id: uuid.UUID) -> EventHead: ...

    async def append(self, event: ShipmentEvent) -> None: ...

    async def events(self, shipment_id: uuid.UUID) -> list[ShipmentEvent]: ...

    async def proof(self, shipment_id: uuid.UUID) -> DeliveryProof | None: ...

    async def add_proof(self, proof: DeliveryProof) -> None: ...


@dataclass(frozen=True, slots=True)
class Carrier:
    """What any business may know about an approved logistics provider."""

    profile_id: uuid.UUID
    tenant_id: uuid.UUID
    legal_name: str
    latitude: float
    longitude: float


class ICarrierDirectory(Protocol):
    async def sync(self, profile: BusinessProfile) -> None:
        """Lists a verified, located logistics provider; removes anything else."""
        ...

    async def find(self, profile_id: uuid.UUID) -> Carrier | None: ...

    async def list_all(self) -> list[Carrier]: ...
