from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

#: Another party's actions that reach the feed. DEPARTED, ARRIVED and CHECKPOINT are left out:
#: they are noise here and stay on the shipment timeline.
CONTRACT_ACTIONS = (
    "OFFERED",
    "COUNTERED",
    "ACCEPTED",
    "REJECTED",
    "CANCELLED",
    "EXPIRED",
    "AUTO_ACCEPTED",
    "DISPUTED",
    "RESOLVED",
    "AMENDMENT_PROPOSED",
    "AMENDED",
    "AMENDMENT_DECLINED",
    "AMENDMENT_WITHDRAWN",
    "PAYMENT_RECEIVED",
    "PAYMENT_SENT",
    "SETTLED",
)
SHIPMENT_ACTIONS = ("ASSIGNED", "DECLINED", "PICKED_UP", "DELIVERED", "PROBLEM", "RESOLVED")
#: A carrier cannot read the contract, so it learns of these from the shipment's own events.
CARRIER_ONLY_SHIPMENT_ACTIONS = ("DISPUTED", "DISPUTE_CLOSED", "CANCELLED")


@dataclass(frozen=True, slots=True)
class FeedRow:
    id: uuid.UUID
    source: str  # CONTRACT or SHIPMENT
    action: str
    contract_id: uuid.UUID | None  # None for a carrier, which cannot see the contract
    shipment_id: uuid.UUID | None
    actor_role: str  # BUYER, SELLER or CARRIER
    actor_name: str | None
    occurred_at: datetime
    unread: bool


@dataclass(frozen=True, slots=True)
class PendingRow:
    kind: str
    contract_id: uuid.UUID | None
    shipment_id: uuid.UUID | None
    since: datetime
    deadline: datetime | None


class INotificationRepository(Protocol):
    """Reads other parties' events and the tenant's own read marker. Row-level security
    limits every row to what the tenant may see."""

    async def feed(self, tenant_id: uuid.UUID, *, limit: int, offset: int) -> list[FeedRow]: ...

    async def unread_count(self, tenant_id: uuid.UUID) -> int: ...

    async def mark_read(self, tenant_id: uuid.UUID) -> None: ...

    async def email_enabled(self, tenant_id: uuid.UUID) -> bool: ...

    async def set_email_enabled(self, tenant_id: uuid.UUID, enabled: bool) -> None: ...

    async def pending(self, tenant_id: uuid.UUID, *, inspection_window: timedelta) -> list[PendingRow]: ...
