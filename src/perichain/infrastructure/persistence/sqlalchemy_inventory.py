from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.ports.inventory import IInventoryLockPort, Reservation
from perichain.domain.common.exceptions import (
    EntityNotFoundException,
    InsufficientStockException,
    InvariantViolationException,
)
from perichain.infrastructure.database.models import ListingModel, ReservationModel

# A listing's reserved_kg is always the sum of its ACTIVE reservations. Running this before
# reading or reserving makes a buyer's release (which cannot touch the seller's listing under
# RLS) take effect the next time the seller's session looks at its stock.
_RECONCILE = text(
    """
    UPDATE listings l
    SET reserved_kg = COALESCE((SELECT sum(r.quantity_kg) FROM reservations r
                                WHERE r.listing_id = l.id AND r.status = 'ACTIVE'), 0),
        updated_at = now()
    WHERE l.reserved_kg IS DISTINCT FROM COALESCE((SELECT sum(r.quantity_kg) FROM reservations r
                                                   WHERE r.listing_id = l.id AND r.status = 'ACTIVE'), 0)
    """
)


async def reconcile_reserved(session: AsyncSession) -> None:
    """Under tenant RLS this touches only the current tenant's listings."""
    await session.execute(_RECONCILE)


class SQLAlchemyInventoryLock(IInventoryLockPort):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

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
        # RLS lets a tenant see only its own listings: someone else's id is simply not found.
        owned = await self._session.execute(
            select(ListingModel.product_category).where(ListingModel.id == listing_id)
        )
        listed = owned.scalar_one_or_none()
        if listed is None:
            raise EntityNotFoundException("Listing", listing_id)
        if product_category is not None and listed != product_category:
            raise InvariantViolationException(
                f"This contract is for {product_category}, but the listing holds {listed}.",
                details=[{"field": "listing_id", "issue": "Wrong product category."}],
            )
        # Free this contract's own hold first, so holding again never counts it twice.
        await self._session.execute(
            update(ReservationModel)
            .where(ReservationModel.contract_id == contract_id, ReservationModel.status == "ACTIVE")
            .values(status="RELEASED", updated_at=func.now())
        )
        await reconcile_reserved(self._session)
        free = (
            await self._session.execute(
                select(ListingModel.available_kg - ListingModel.reserved_kg).where(ListingModel.id == listing_id)
            )
        ).scalar_one()
        if free < Decimal(str(quantity_kg)):
            raise InsufficientStockException()  # the request's transaction rolls back
        await self._session.execute(
            pg_insert(ReservationModel)
            .values(
                id=uuid.uuid4(),
                contract_id=contract_id,
                listing_id=listing_id,
                buyer_tenant_id=buyer_tenant_id,
                seller_tenant_id=seller_tenant_id,
                quantity_kg=quantity_kg,
                status="ACTIVE",
                created_at=func.now(),
                updated_at=func.now(),
            )
            .on_conflict_do_update(
                index_elements=["contract_id"],
                set_={
                    "listing_id": listing_id,
                    "quantity_kg": quantity_kg,
                    "status": "ACTIVE",
                    "updated_at": func.now(),
                },
            )
        )
        await reconcile_reserved(self._session)
        return Reservation(contract_id=contract_id, listing_id=listing_id, quantity_kg=quantity_kg)

    async def resize(self, *, contract_id: uuid.UUID, quantity_kg: float) -> None:
        wanted = Decimal(str(quantity_kg))
        row = (
            await self._session.execute(
                select(ReservationModel).where(
                    ReservationModel.contract_id == contract_id, ReservationModel.status == "ACTIVE"
                )
            )
        ).scalar_one_or_none()
        if row is None or row.quantity_kg == wanted:
            return
        await reconcile_reserved(self._session)
        # Column reads, not the ORM object: the reconcile above is a bulk UPDATE the identity map misses.
        free = (
            await self._session.execute(
                select(ListingModel.available_kg - ListingModel.reserved_kg).where(
                    ListingModel.id == row.listing_id
                )
            )
        ).scalar_one()
        if free + row.quantity_kg < wanted:
            raise InsufficientStockException()
        await self._session.execute(
            update(ReservationModel)
            .where(ReservationModel.contract_id == contract_id, ReservationModel.status == "ACTIVE")
            .values(quantity_kg=wanted, updated_at=func.now())
        )
        await reconcile_reserved(self._session)

    async def consume(self, *, contract_id: uuid.UUID) -> None:
        # ponytail: a consumed reservation is stored as RELEASED; the SHIPPED event is the record.
        # Add a CONSUMED status if stock reporting ever needs to tell the two apart.
        row = (
            await self._session.execute(
                update(ReservationModel)
                .where(ReservationModel.contract_id == contract_id, ReservationModel.status == "ACTIVE")
                .values(status="RELEASED", updated_at=func.now())
                .returning(ReservationModel.listing_id, ReservationModel.quantity_kg)
            )
        ).first()
        if row is None:
            raise InvariantViolationException("No stock is reserved for this contract.")
        await reconcile_reserved(self._session)  # first: reserved_kg may never exceed available_kg
        taken = await self._session.execute(
            update(ListingModel)
            .where(ListingModel.id == row.listing_id, ListingModel.available_kg >= row.quantity_kg)
            .values(available_kg=ListingModel.available_kg - row.quantity_kg, updated_at=func.now())
            .returning(ListingModel.id)
        )
        if taken.scalar_one_or_none() is None:
            raise InsufficientStockException()

    async def release(self, *, contract_id: uuid.UUID) -> None:
        await self._session.execute(
            update(ReservationModel)
            .where(ReservationModel.contract_id == contract_id, ReservationModel.status == "ACTIVE")
            .values(status="RELEASED", updated_at=func.now())
        )
