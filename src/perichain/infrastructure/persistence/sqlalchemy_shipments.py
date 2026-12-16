from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import Uuid, delete, func, or_, select
from sqlalchemy import cast as sql_cast
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.ports.shipments import Carrier, ICarrierDirectory, IShipmentRepository
from perichain.domain.contracts.events import EventHead
from perichain.domain.identity.models import UserRole
from perichain.domain.registry.profile import BusinessProfile
from perichain.domain.shipments.shipment import (
    DeliveryProof,
    Payload,
    Shipment,
    ShipmentEvent,
    ShipmentState,
)
from perichain.infrastructure.database.models import (
    CarrierDirectoryModel,
    DeliveryProofModel,
    ShipmentEventModel,
    ShipmentModel,
)

_CALLER = sql_cast(func.nullif(func.current_setting("app.tenant_id", True), ""), Uuid)
_BUYER_OR_SELLER = or_(
    ShipmentModel.buyer_tenant_id == _CALLER, ShipmentModel.seller_tenant_id == _CALLER
)
_MINE = or_(_BUYER_OR_SELLER, ShipmentModel.carrier_tenant_id == _CALLER)

# Columns an update may change; the database trigger protects the rest.
_MUTABLE = (
    "carrier_tenant_id",
    "carrier_name",
    "problem_by_tenant_id",
    "delivered_at",
    "updated_at",
)


def _to_domain(row: ShipmentModel) -> Shipment:
    return Shipment(
        id=row.id,
        created_at=row.created_at,
        updated_at=row.updated_at,
        contract_id=row.contract_id,
        buyer_tenant_id=row.buyer_tenant_id,
        seller_tenant_id=row.seller_tenant_id,
        carrier_tenant_id=row.carrier_tenant_id,
        carrier_name=row.carrier_name,
        state=ShipmentState(row.state),
        resume_state=ShipmentState(row.resume_state) if row.resume_state else None,
        problem_by_tenant_id=row.problem_by_tenant_id,
        details=cast("dict[str, str | float]", dict(row.details)),
        vehicle_number=row.vehicle_number,
        driver_name=row.driver_name,
        driver_phone=row.driver_phone,
        planned_pickup_at=row.planned_pickup_at,
        delivered_at=row.delivered_at,
    )


class SQLAlchemyShipmentRepository(IShipmentRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _one(self, clause: Any, *, lock: bool) -> Shipment | None:
        statement = select(ShipmentModel).where(clause)
        if lock:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        row = (await self._session.execute(statement)).scalar_one_or_none()
        return _to_domain(row) if row else None

    async def get(self, shipment_id: uuid.UUID, *, lock: bool = False) -> Shipment | None:
        return await self._one(ShipmentModel.id == shipment_id, lock=lock)

    async def get_by_contract(self, contract_id: uuid.UUID, *, lock: bool = False) -> Shipment | None:
        return await self._one(ShipmentModel.contract_id == contract_id, lock=lock)

    async def list_mine(self, *, limit: int, offset: int) -> list[Shipment]:
        statement = (
            select(ShipmentModel)
            .where(_MINE)
            .order_by(ShipmentModel.created_at.desc(), ShipmentModel.id)
            .limit(limit)
            .offset(offset)
        )
        return [_to_domain(row) for row in (await self._session.execute(statement)).scalars()]

    async def count_mine(self) -> int:
        statement = select(func.count()).select_from(ShipmentModel).where(_MINE)
        return int((await self._session.execute(statement)).scalar_one())

    async def list_delivered_before(self, cutoff: datetime) -> list[Shipment]:
        statement = (
            select(ShipmentModel)
            .where(
                _BUYER_OR_SELLER,
                ShipmentModel.state == ShipmentState.DELIVERED.value,
                ShipmentModel.delivered_at <= cutoff,
            )
            .order_by(ShipmentModel.contract_id)  # one lock order across sweeps
        )
        return [_to_domain(row) for row in (await self._session.execute(statement)).scalars()]

    async def save(self, shipment: Shipment) -> None:
        row = await self._session.get(ShipmentModel, shipment.id)
        if row is None:
            row = ShipmentModel(
                id=shipment.id,
                created_at=shipment.created_at,
                contract_id=shipment.contract_id,
                buyer_tenant_id=shipment.buyer_tenant_id,
                seller_tenant_id=shipment.seller_tenant_id,
                details=dict(shipment.details),
                vehicle_number=shipment.vehicle_number,
                driver_name=shipment.driver_name,
                driver_phone=shipment.driver_phone,
                planned_pickup_at=shipment.planned_pickup_at,
            )
            self._session.add(row)
        row.state = shipment.state.value
        row.resume_state = shipment.resume_state.value if shipment.resume_state else None
        for name in _MUTABLE:
            setattr(row, name, getattr(shipment, name))
        await self._session.flush()

    async def head(self, shipment_id: uuid.UUID) -> EventHead:
        row = (
            await self._session.execute(
                select(ShipmentEventModel.seq, ShipmentEventModel.hash)
                .where(ShipmentEventModel.shipment_id == shipment_id)
                .order_by(ShipmentEventModel.seq.desc())
                .limit(1)
            )
        ).first()
        return EventHead() if row is None else EventHead(seq=row.seq, hash=row.hash)

    async def append(self, event: ShipmentEvent) -> None:
        self._session.add(
            ShipmentEventModel(
                id=uuid.uuid4(),
                shipment_id=event.shipment_id,
                seq=event.seq,
                prev_hash=event.prev_hash,
                hash=event.hash,
                actor_tenant_id=event.actor_tenant_id,
                actor_user_id=event.actor_user_id,
                action=event.action,
                payload=dict(event.payload),
            )
        )
        await self._session.flush()

    async def events(self, shipment_id: uuid.UUID) -> list[ShipmentEvent]:
        statement = (
            select(ShipmentEventModel)
            .where(ShipmentEventModel.shipment_id == shipment_id)
            .order_by(ShipmentEventModel.seq)
        )
        return [
            ShipmentEvent(
                shipment_id=row.shipment_id,
                seq=row.seq,
                prev_hash=row.prev_hash,
                hash=row.hash,
                actor_tenant_id=row.actor_tenant_id,
                actor_user_id=row.actor_user_id,
                action=row.action,
                payload=cast(Payload, dict(row.payload)),
                occurred_at=row.occurred_at,
            )
            for row in (await self._session.execute(statement)).scalars()
        ]

    async def proof(self, shipment_id: uuid.UUID) -> DeliveryProof | None:
        row = (
            await self._session.execute(
                select(DeliveryProofModel).where(DeliveryProofModel.shipment_id == shipment_id)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return DeliveryProof(
            shipment_id=row.shipment_id,
            quantity_received_kg=float(row.quantity_received_kg),
            condition=row.condition,
            accepted=row.accepted,
            notes=row.notes,
            photo_keys=tuple(row.photo_keys),
            recorded_by_user_id=row.recorded_by_user_id,
            received_grade=row.received_grade,
        )

    async def add_proof(self, proof: DeliveryProof) -> None:
        self._session.add(
            DeliveryProofModel(
                shipment_id=proof.shipment_id,
                quantity_received_kg=Decimal(str(proof.quantity_received_kg)),
                condition=proof.condition,
                accepted=proof.accepted,
                notes=proof.notes,
                photo_keys=list(proof.photo_keys),
                recorded_by_user_id=proof.recorded_by_user_id,
                received_grade=proof.received_grade,
            )
        )
        await self._session.flush()


def _listable(profile: BusinessProfile) -> bool:
    return profile.role is UserRole.LOGISTICS_PROVIDER and profile.searchable


def _carrier_of(profile: BusinessProfile) -> Carrier:
    assert profile.latitude is not None and profile.longitude is not None
    return Carrier(
        profile_id=profile.id,
        tenant_id=profile.tenant_id,
        legal_name=profile.legal_name,
        latitude=profile.latitude,
        longitude=profile.longitude,
    )


class SQLAlchemyCarrierDirectory(ICarrierDirectory):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def sync(self, profile: BusinessProfile) -> None:
        if profile.role is not UserRole.LOGISTICS_PROVIDER:
            return
        await self._session.execute(
            delete(CarrierDirectoryModel).where(CarrierDirectoryModel.tenant_id == profile.tenant_id)
        )
        if _listable(profile):
            carrier = _carrier_of(profile)
            self._session.add(
                CarrierDirectoryModel(
                    profile_id=carrier.profile_id,
                    tenant_id=carrier.tenant_id,
                    legal_name=carrier.legal_name,
                    latitude=carrier.latitude,
                    longitude=carrier.longitude,
                )
            )
        await self._session.flush()

    async def find(self, profile_id: uuid.UUID) -> Carrier | None:
        return next((c for c in await self.list_all() if c.profile_id == profile_id), None)

    async def list_all(self) -> list[Carrier]:
        # ponytail: the whole directory is read and sorted in Python; add a distance query
        # and paging once there are thousands of carriers.
        rows = (await self._session.execute(select(CarrierDirectoryModel))).scalars()
        return [
            Carrier(
                profile_id=r.profile_id,
                tenant_id=r.tenant_id,
                legal_name=r.legal_name,
                latitude=r.latitude,
                longitude=r.longitude,
            )
            for r in rows
        ]


class InMemoryCarrierDirectory(ICarrierDirectory):
    def __init__(self) -> None:
        self._carriers: dict[uuid.UUID, Carrier] = {}

    async def sync(self, profile: BusinessProfile) -> None:
        self._carriers.pop(profile.tenant_id, None)
        if _listable(profile):
            self._carriers[profile.tenant_id] = _carrier_of(profile)

    async def find(self, profile_id: uuid.UUID) -> Carrier | None:
        return next((c for c in self._carriers.values() if c.profile_id == profile_id), None)

    async def list_all(self) -> list[Carrier]:
        return list(self._carriers.values())
