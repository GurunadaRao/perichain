from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class Reservation:
    """Stock held for one contract. Written only in the seller's session."""

    contract_id: uuid.UUID
    listing_id: uuid.UUID
    quantity_kg: float


class IInventoryLockPort(Protocol):
    """Reserve and release a seller's listing for a contract.

    ``lock_listing`` must run in the seller's own session: that is what lets plain
    tenant row-level security guard the stock. Both calls are idempotent per contract.
    """

    async def lock_listing(
        self,
        *,
        listing_id: uuid.UUID,
        contract_id: uuid.UUID,
        buyer_tenant_id: uuid.UUID,
        seller_tenant_id: uuid.UUID,
        quantity_kg: float,
        product_category: str | None,
    ) -> Reservation:
        """Hold the quantity for the contract. A released hold is taken up again, on this
        listing or another; calling twice holds once. ``INSUFFICIENT_STOCK`` (409) if the
        listing is short, invariant violation if it lists a different product."""
        ...

    async def resize(self, *, contract_id: uuid.UUID, quantity_kg: float) -> None:
        """Change an active hold to a new quantity on its own listing (seller's session).
        Does nothing when no hold is active; ``INSUFFICIENT_STOCK`` if the listing is short."""
        ...

    async def consume(self, *, contract_id: uuid.UUID) -> None:
        """The reserved goods left the seller: take them off the listing. Seller's session only."""
        ...

    async def release(self, *, contract_id: uuid.UUID) -> None:
        """Free the reservation. Either party may call it. The listing's ``reserved_kg`` is
        derived from active reservations, so it is corrected when the seller next reads it."""
        ...
