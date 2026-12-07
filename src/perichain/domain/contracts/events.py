from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

GENESIS_HASH = "0" * 64

Payload = Mapping[str, str | int | float | bool | None]


@dataclass(frozen=True, slots=True)
class EventHead:
    """Where a contract's event chain currently ends (read under the contract row lock)."""

    seq: int = 0
    hash: str = GENESIS_HASH


@dataclass(frozen=True, slots=True)
class ContractEvent:
    """One link in a contract's hash chain, readable by both parties.

    ``occurred_at`` is stamped by the database clock when the row is stored, so it is
    deliberately not part of the hash: the chain proves order and content, the database
    proves when.
    """

    contract_id: uuid.UUID
    seq: int
    prev_hash: str
    hash: str
    actor_tenant_id: uuid.UUID
    actor_user_id: uuid.UUID
    action: str
    payload: Payload
    buyer_tenant_id: uuid.UUID
    seller_tenant_id: uuid.UUID
    occurred_at: datetime | None = None

    @classmethod
    def create(
        cls,
        *,
        contract_id: uuid.UUID,
        head: EventHead,
        actor_tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        action: str,
        payload: Payload,
        buyer_tenant_id: uuid.UUID,
        seller_tenant_id: uuid.UUID,
    ) -> ContractEvent:
        draft = cls(
            contract_id=contract_id,
            seq=head.seq + 1,
            prev_hash=head.hash,
            hash="",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            action=action,
            payload=dict(payload),
            buyer_tenant_id=buyer_tenant_id,
            seller_tenant_id=seller_tenant_id,
        )
        return replace(draft, hash=draft.compute_hash())

    def compute_hash(self) -> str:
        canonical = json.dumps(
            {
                "contract_id": str(self.contract_id),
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


def verify_chain(events: Sequence[ContractEvent]) -> bool:
    """True when the events are one unbroken, untampered chain starting at seq 1.

    Either party can run this over the events it can read; it needs no secret.
    """
    head = EventHead()
    for event in events:
        if event.seq != head.seq + 1 or event.prev_hash != head.hash:
            return False
        if event.compute_hash() != event.hash:
            return False
        head = EventHead(seq=event.seq, hash=event.hash)
    return True
