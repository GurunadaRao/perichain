from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import Enum

from perichain.domain.common.entity import BaseEntity
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.contracts.events import EventHead

Payload = dict[str, str | int | float | bool | None]


class ShipmentState(str, Enum):
    PLANNED = "PLANNED"
    ASSIGNED = "ASSIGNED"
    PICKED_UP = "PICKED_UP"
    IN_TRANSIT = "IN_TRANSIT"
    ARRIVED = "ARRIVED"
    DELIVERED = "DELIVERED"
    CLOSED = "CLOSED"
    EXCEPTION = "EXCEPTION"
    CANCELLED = "CANCELLED"


class Role(str, Enum):
    SELLER = "SELLER"
    BUYER = "BUYER"
    CARRIER = "CARRIER"
    PLATFORM = "PLATFORM"


S = ShipmentState
#: Goods have left the seller but the carrier has not claimed delivery.
MOVING = (S.PICKED_UP, S.IN_TRANSIT, S.ARRIVED)
AFTER_PICKUP = (*MOVING, S.DELIVERED, S.EXCEPTION)


@dataclass(frozen=True, slots=True)
class Actor:
    tenant_id: uuid.UUID
    user_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class ShipmentEvent:
    """One link in a shipment's hash chain, hashed the same way as a contract event."""

    shipment_id: uuid.UUID
    seq: int
    prev_hash: str
    hash: str
    actor_tenant_id: uuid.UUID
    actor_user_id: uuid.UUID
    action: str
    payload: Payload
    occurred_at: datetime | None = None

    def compute_hash(self) -> str:
        canonical = json.dumps(
            {
                "shipment_id": str(self.shipment_id),
                "seq": self.seq,
                "prev_hash": self.prev_hash,
                "actor_tenant_id": str(self.actor_tenant_id),
                "actor_user_id": str(self.actor_user_id),
                "action": self.action,
                "payload": dict(self.payload),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _refuse(message: str, code: str) -> InvariantViolationException:
    return InvariantViolationException(message, code=code)


@dataclass(kw_only=True)
class Shipment(BaseEntity):
    """One delivery for one contract, seen by buyer, seller and carrier.

    ``details`` is a copy of what a carrier needs from the contract. It never holds the
    price or penalties, because a carrier is not a party to the contract.
    """

    contract_id: uuid.UUID
    buyer_tenant_id: uuid.UUID
    seller_tenant_id: uuid.UUID
    details: dict[str, str | float]
    vehicle_number: str
    driver_name: str
    driver_phone: str
    planned_pickup_at: datetime
    state: ShipmentState = ShipmentState.PLANNED
    carrier_tenant_id: uuid.UUID | None = None
    carrier_name: str | None = None
    resume_state: ShipmentState | None = None
    problem_by_tenant_id: uuid.UUID | None = None  # None while the contract is disputed
    delivered_at: datetime | None = None

    def role_of(self, tenant_id: uuid.UUID) -> Role | None:
        """What a tenant is here. A seller or buyer carrying its own goods reads as itself."""
        if tenant_id == self.seller_tenant_id:
            return Role.SELLER
        if tenant_id == self.buyer_tenant_id:
            return Role.BUYER
        if tenant_id == self.carrier_tenant_id:
            return Role.CARRIER
        return None

    # -- rules ---------------------------------------------------------------
    def _need(self, *states: ShipmentState) -> None:
        if self.state not in states:
            allowed = " or ".join(s.value for s in states)
            raise _refuse(
                f"Shipment must be {allowed} (current state: {self.state.value}).",
                "SHIPMENT_WRONG_STATE",
            )

    def _need_seller(self, actor: Actor) -> None:
        if actor.tenant_id != self.seller_tenant_id:
            raise _refuse("Only the seller can do this.", "NOT_SHIPMENT_SELLER")

    def _need_carrier(self, actor: Actor) -> None:
        if actor.tenant_id != self.carrier_tenant_id:
            raise _refuse("Only the carrier can do this.", "NOT_SHIPMENT_CARRIER")

    def event(
        self,
        action: str,
        actor: Actor,
        head: EventHead,
        *,
        by: Role | None = None,
        extra: Payload | None = None,
    ) -> ShipmentEvent:
        role = by or self.role_of(actor.tenant_id) or Role.PLATFORM
        details = {k: v for k, v in (extra or {}).items() if v is not None}
        draft = ShipmentEvent(
            shipment_id=self.id,
            seq=head.seq + 1,
            prev_hash=head.hash,
            hash="",
            actor_tenant_id=actor.tenant_id,
            actor_user_id=actor.user_id,
            action=action,
            payload={"state": self.state.value, "by": role.value, **details},
        )
        return replace(draft, hash=draft.compute_hash())

    def _move(
        self,
        state: ShipmentState,
        action: str,
        actor: Actor,
        head: EventHead,
        *,
        by: Role | None = None,
        extra: Payload | None = None,
    ) -> ShipmentEvent:
        self.state = state
        self.updated_at = datetime.now(UTC)
        return self.event(action, actor, head, by=by, extra=extra)

    # -- actions -------------------------------------------------------------
    def assign(
        self, actor: Actor, head: EventHead, *, carrier_tenant_id: uuid.UUID, carrier_name: str
    ) -> ShipmentEvent:
        self._need_seller(actor)
        self._need(S.PLANNED, S.ASSIGNED)
        self.carrier_tenant_id, self.carrier_name = carrier_tenant_id, carrier_name
        return self._move(S.ASSIGNED, "ASSIGNED", actor, head, extra={"carrier": carrier_name})

    def decline(self, actor: Actor, head: EventHead) -> ShipmentEvent:
        # The carrier id stays until the seller reassigns: clearing it would hide the row
        # from the very session that is writing it.
        self._need_carrier(actor)
        self._need(S.ASSIGNED)
        return self._move(S.PLANNED, "DECLINED", actor, head, by=Role.CARRIER)

    def pickup(self, actor: Actor, head: EventHead) -> ShipmentEvent:
        self._need_seller(actor)
        self._need(S.ASSIGNED)
        return self._move(S.PICKED_UP, "PICKED_UP", actor, head)

    def depart(self, actor: Actor, head: EventHead) -> ShipmentEvent:
        self._need_carrier(actor)
        self._need(S.PICKED_UP)
        return self._move(S.IN_TRANSIT, "DEPARTED", actor, head, by=Role.CARRIER)

    def arrive(self, actor: Actor, head: EventHead) -> ShipmentEvent:
        self._need_carrier(actor)
        self._need(S.IN_TRANSIT)
        return self._move(S.ARRIVED, "ARRIVED", actor, head, by=Role.CARRIER)

    def deliver(self, actor: Actor, head: EventHead) -> ShipmentEvent:
        self._need_carrier(actor)
        self._need(S.ARRIVED)
        self.delivered_at = datetime.now(UTC)
        return self._move(S.DELIVERED, "DELIVERED", actor, head, by=Role.CARRIER)

    def checkpoint(
        self, actor: Actor, head: EventHead, *, latitude: float, longitude: float, note: str | None
    ) -> ShipmentEvent:
        self._need_carrier(actor)
        self._need(*MOVING)
        return self.event(
            "CHECKPOINT",
            actor,
            head,
            by=Role.CARRIER,
            extra={"latitude": latitude, "longitude": longitude, "note": note},
        )

    def report_problem(self, actor: Actor, head: EventHead, reason: str) -> ShipmentEvent:
        # Not from DELIVERED: there the buyer answers with proof or a dispute, so a problem
        # report can never be used to stall the inspection window.
        self._need(*MOVING)
        if not reason.strip():
            raise _refuse("Say what went wrong.", "SHIPMENT_REASON_REQUIRED")
        self.resume_state, self.problem_by_tenant_id = self.state, actor.tenant_id
        return self._move(S.EXCEPTION, "PROBLEM", actor, head, extra={"reason": reason.strip()[:256]})

    def clear_problem(self, actor: Actor, head: EventHead) -> ShipmentEvent:
        self._need(S.EXCEPTION)
        if self.problem_by_tenant_id != actor.tenant_id or self.resume_state is None:
            raise _refuse("Only whoever reported the problem can clear it.", "NOT_PROBLEM_REPORTER")
        back = self.resume_state
        self.resume_state, self.problem_by_tenant_id = None, None
        return self._move(back, "RESOLVED", actor, head)

    def close(self, actor: Actor, head: EventHead, action: str) -> ShipmentEvent:
        """Delivery settled: by proof, by a lapsed window, or by the platform."""
        self._need(*AFTER_PICKUP)
        self.resume_state, self.problem_by_tenant_id = None, None
        return self._move(S.CLOSED, action, actor, head)

    def hold_for_dispute(self, actor: Actor, head: EventHead) -> ShipmentEvent:
        self._need(*AFTER_PICKUP)
        if self.state is not S.EXCEPTION:
            self.resume_state = self.state
        self.problem_by_tenant_id = None
        return self._move(S.EXCEPTION, "DISPUTED", actor, head)

    def cancel(self, actor: Actor, head: EventHead) -> ShipmentEvent:
        self.resume_state, self.problem_by_tenant_id = None, None
        return self._move(S.CANCELLED, "CANCELLED", actor, head)

    def window_lapsed(self, window: timedelta, *, at: datetime | None = None) -> bool:
        return (
            self.state is S.DELIVERED
            and self.delivered_at is not None
            and (at or datetime.now(UTC)) >= self.delivered_at + window
        )


@dataclass(frozen=True, slots=True)
class DeliveryProof:
    """What the buyer found. Written once."""

    shipment_id: uuid.UUID
    quantity_received_kg: float
    condition: str
    accepted: bool
    notes: str | None
    photo_keys: tuple[str, ...]
    recorded_by_user_id: uuid.UUID
    received_grade: str | None = None
