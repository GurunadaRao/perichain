from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class BatchLock:
    """Evidence that a seller's batch was reserved for an accepted contract."""

    lock_id: uuid.UUID
    tenant_id: uuid.UUID
    contract_id: uuid.UUID
    batch_id: uuid.UUID
    quantity_kg: float


class IInventoryLockPort(Protocol):
    """Fine-grained write port: reserve a batch once a contract is accepted."""

    async def lock_batch(
        self,
        *,
        tenant_id: uuid.UUID,
        contract_id: uuid.UUID,
        batch_id: uuid.UUID,
        quantity_kg: float,
    ) -> BatchLock:
        """Idempotently create or return the existing reservation for this contract."""
        ...
