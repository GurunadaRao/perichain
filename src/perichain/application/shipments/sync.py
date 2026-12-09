"""Keeps a contract's shipment in step when the contract itself changes."""

from __future__ import annotations

import uuid
from enum import Enum

from perichain.application.ports.shipments import IShipmentRepository
from perichain.domain.shipments.shipment import Actor, ShipmentState


class ContractChange(str, Enum):
    CANCELLED = "CANCELLED"
    DISPUTED = "DISPUTED"
    UPHELD = "UPHELD"  # the platform found the delivery good
    BREACHED = "BREACHED"


async def sync_shipment(
    shipments: IShipmentRepository, contract_id: uuid.UUID, actor: Actor, change: ContractChange
) -> None:
    """Call while holding the contract row lock (lock order is contract, then shipment)."""
    shipment = await shipments.get_by_contract(contract_id, lock=True)
    if shipment is None or shipment.state in (ShipmentState.CLOSED, ShipmentState.CANCELLED):
        return
    head = await shipments.head(shipment.id)
    if change is ContractChange.DISPUTED:
        event = shipment.hold_for_dispute(actor, head)
    elif change is ContractChange.UPHELD:
        event = shipment.close(actor, head, "DISPUTE_CLOSED")
    else:
        event = shipment.cancel(actor, head)
    await shipments.append(event)
    await shipments.save(shipment)
