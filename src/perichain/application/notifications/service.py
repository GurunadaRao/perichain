from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from perichain.application.ports.notifications import FeedRow, INotificationRepository, PendingRow

_ROLE_LABEL = {"BUYER": "The buyer", "SELLER": "The seller", "CARRIER": "The carrier", "PLATFORM": "The platform"}

# What the other party did. Event payloads are not shown to the other side, so the text
# says what happened and never why.
_FEED_TEXT = {
    ("CONTRACT", "OFFERED"): "sent an offer",
    ("CONTRACT", "COUNTERED"): "answered with new terms",
    ("CONTRACT", "ACCEPTED"): "accepted the contract",
    ("CONTRACT", "REJECTED"): "rejected the offer",
    ("CONTRACT", "CANCELLED"): "cancelled the contract",
    ("CONTRACT", "EXPIRED"): "cancelled the contract after its delivery window closed",
    ("CONTRACT", "DISPUTED"): "raised a dispute",
    ("CONTRACT", "RESOLVED"): "resolved the dispute",
    ("CONTRACT", "AMENDMENT_PROPOSED"): "proposed an amendment",
    ("CONTRACT", "AMENDED"): "approved the amendment; the new terms apply",
    ("CONTRACT", "AMENDMENT_DECLINED"): "declined the amendment",
    ("CONTRACT", "AMENDMENT_WITHDRAWN"): "withdrew the amendment",
    ("CONTRACT", "PAYMENT_RECEIVED"): "confirmed the payment was received",
    ("CONTRACT", "PAYMENT_SENT"): "confirmed the payment was sent",
    ("CONTRACT", "SETTLED"): "confirmed payment; the contract is settled",
    ("SHIPMENT", "ASSIGNED"): "assigned a carrier",
    ("SHIPMENT", "DECLINED"): "declined the shipment",
    ("SHIPMENT", "PICKED_UP"): "picked up the goods",
    ("SHIPMENT", "DELIVERED"): "marked the goods delivered",
    ("SHIPMENT", "PROBLEM"): "reported a problem with the shipment",
    ("SHIPMENT", "RESOLVED"): "cleared the problem with the shipment",
    ("SHIPMENT", "DISPUTED"): "raised a dispute; the shipment is on hold",
    ("SHIPMENT", "DISPUTE_CLOSED"): "closed the dispute; the delivery stands",
    ("SHIPMENT", "CANCELLED"): "cancelled the shipment",
}

_PENDING_TEXT = {
    "ANSWER_OFFER": "Answer the offer: accept, counter or reject",
    "ANSWER_COUNTER": "Answer the counter-offer: accept, counter or reject",
    "APPROVE_AMENDMENT": "Approve or decline the proposed amendment",
    "INSPECT_DELIVERY": "Inspect the delivery and record your proof, or it is accepted when the window closes",
    "SHIPMENT_ASSIGNED": "A shipment is assigned to you",
    "CONFIRM_PAYMENT": "The contract is fulfilled: confirm the payment",
}


@dataclass(frozen=True, slots=True)
class NotificationView:
    id: uuid.UUID
    kind: str  # CONTRACT or SHIPMENT
    action: str
    contract_id: uuid.UUID | None
    shipment_id: uuid.UUID | None
    actor_role: str
    actor_name: str | None
    text: str
    occurred_at: datetime
    unread: bool


@dataclass(frozen=True, slots=True)
class PendingView:
    kind: str
    contract_id: uuid.UUID | None
    shipment_id: uuid.UUID | None
    text: str
    since: datetime
    deadline: datetime | None


def describe(row: FeedRow) -> str:
    """One line saying what happened. Shared by the in-app feed and the emails."""
    if (row.source, row.action) == ("CONTRACT", "AUTO_ACCEPTED"):
        # Its actor is whoever ran the settlement, so the line names nobody.
        return "The inspection window closed, so the delivery was accepted"
    who = row.actor_name or _ROLE_LABEL.get(row.actor_role, "The other party")
    return f"{who} {_FEED_TEXT.get((row.source, row.action), row.action.lower())}"


def _notification(row: FeedRow) -> NotificationView:
    return NotificationView(
        id=row.id,
        kind=row.source,
        action=row.action,
        contract_id=row.contract_id,
        shipment_id=row.shipment_id,
        actor_role=row.actor_role,
        actor_name=row.actor_name,
        text=describe(row),
        occurred_at=row.occurred_at,
        unread=row.unread,
    )


def _pending(row: PendingRow) -> PendingView:
    return PendingView(
        kind=row.kind,
        contract_id=row.contract_id,
        shipment_id=row.shipment_id,
        text=_PENDING_TEXT.get(row.kind, row.kind),
        since=row.since,
        deadline=row.deadline,
    )


class NotificationService:
    """The in-app centre. Nothing is stored per notification: the feed reads the other
    parties' events, so it cannot disagree with the audit chain."""

    def __init__(self, *, notifications: INotificationRepository, inspection_window: timedelta) -> None:
        self._repo = notifications
        self._window = inspection_window

    async def feed(self, tenant_id: uuid.UUID, *, limit: int, offset: int) -> list[NotificationView]:
        return [_notification(row) for row in await self._repo.feed(tenant_id, limit=limit, offset=offset)]

    async def unread_count(self, tenant_id: uuid.UUID) -> int:
        return await self._repo.unread_count(tenant_id)

    async def mark_read(self, tenant_id: uuid.UUID) -> None:
        await self._repo.mark_read(tenant_id)

    async def email_enabled(self, tenant_id: uuid.UUID) -> bool:
        return await self._repo.email_enabled(tenant_id)

    async def set_email_enabled(self, tenant_id: uuid.UUID, enabled: bool) -> None:
        await self._repo.set_email_enabled(tenant_id, enabled)

    async def pending(self, tenant_id: uuid.UUID) -> list[PendingView]:
        """What needs an answer now. Deadlines first, then the longest waiting."""
        rows = await self._repo.pending(tenant_id, inspection_window=self._window)
        rows.sort(key=lambda r: (r.deadline is None, r.deadline or r.since))
        return [_pending(row) for row in rows]
