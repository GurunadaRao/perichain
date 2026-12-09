from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Uuid, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.ports.repositories import IContractRepository
from perichain.domain.common.value_objects import GeoCoordinates, Money, TemperatureRange
from perichain.domain.contracts.aggregate import Contract, Party, PendingAmendment
from perichain.domain.contracts.state_machine import ContractState
from perichain.domain.contracts.terms import ContractTerms, ContractVersion
from perichain.infrastructure.database.models import ContractModel, ContractVersionModel

_CALLER = cast(func.nullif(func.current_setting("app.tenant_id", True), ""), Uuid)
_MINE = or_(ContractModel.buyer_tenant_id == _CALLER, ContractModel.seller_tenant_id == _CALLER)


def terms_to_json(terms: ContractTerms) -> dict[str, Any]:
    return {
        "commodity_name": terms.commodity_name,
        "quantity_kg": str(terms.quantity_kg),
        "quality_grade": terms.quality_grade,
        "price_per_kg": str(terms.price_per_kg.amount),
        "currency": terms.price_per_kg.currency,
        "temperature_min_c": terms.temperature_range.min_celsius,
        "temperature_max_c": terms.temperature_range.max_celsius,
        "pickup": [terms.pickup_location.latitude, terms.pickup_location.longitude],
        "delivery": [terms.delivery_location.latitude, terms.delivery_location.longitude],
        "window_start": terms.delivery_window_start.isoformat(),
        "window_end": terms.delivery_window_end.isoformat(),
        "penalty_per_hour_delay": str(terms.penalty_per_hour_delay.amount),
        "penalty_per_excursion_hour": str(terms.penalty_per_excursion_hour.amount),
        "product_category": terms.product_category,
    }


def terms_from_json(data: dict[str, Any]) -> ContractTerms:
    currency = data["currency"]
    return ContractTerms(
        product_category=data.get("product_category"),
        commodity_name=data["commodity_name"],
        quantity_kg=Decimal(data["quantity_kg"]),
        quality_grade=data["quality_grade"],
        price_per_kg=Money(amount=Decimal(data["price_per_kg"]), currency=currency),
        temperature_range=TemperatureRange(
            min_celsius=data["temperature_min_c"], max_celsius=data["temperature_max_c"]
        ),
        pickup_location=GeoCoordinates(latitude=data["pickup"][0], longitude=data["pickup"][1]),
        delivery_location=GeoCoordinates(latitude=data["delivery"][0], longitude=data["delivery"][1]),
        delivery_window_start=datetime.fromisoformat(data["window_start"]),
        delivery_window_end=datetime.fromisoformat(data["window_end"]),
        penalty_per_hour_delay=Money(amount=Decimal(data["penalty_per_hour_delay"]), currency=currency),
        penalty_per_excursion_hour=Money(
            amount=Decimal(data["penalty_per_excursion_hour"]), currency=currency
        ),
    )


def _to_domain(row: ContractModel) -> Contract:
    terms = terms_from_json(row.terms)
    return Contract(
        id=row.id,
        created_at=row.created_at,
        updated_at=row.updated_at,
        buyer_tenant_id=row.buyer_tenant_id,
        seller_tenant_id=row.seller_tenant_id,
        creator_tenant_id=row.creator_tenant_id,
        initiated_by=Party(row.initiated_by),
        created_by_user_id=row.created_by_user_id,
        buyer_name=row.buyer_name,
        seller_name=row.seller_name,
        active_terms=terms,
        state=ContractState(row.state),
        current_version=row.current_version,
        # ponytail: only version 1 exists (amendments are out of scope), so it is rebuilt from
        # the row instead of read back; load contract_versions here when amendments ship.
        versions=[
            ContractVersion(
                contract_id=row.id,
                version_number=1,
                terms=terms,
                created_by_user_id=row.created_by_user_id,
                status="ACTIVE",
            )
        ],
        locked_listing_id=row.locked_listing_id,
        locked_at=row.locked_at,
        proposed_by=Party(row.proposed_by) if row.proposed_by else None,
        pending=PendingAmendment(
            terms=terms_from_json(row.pending_terms),
            by=Party(row.pending_by or ""),
            reason=row.pending_reason or "",
        )
        if row.pending_terms
        else None,
    )


def _version_row(contract: Contract, version: ContractVersion) -> ContractVersionModel:
    return ContractVersionModel(
        id=version.id,
        contract_id=contract.id,
        buyer_tenant_id=contract.buyer_tenant_id,
        seller_tenant_id=contract.seller_tenant_id,
        version_number=version.version_number,
        terms=terms_to_json(version.terms),
        created_by_user_id=version.created_by_user_id,
        change_reason=version.change_reason,
        status=version.status,
        approved_by_user_id=version.approved_by_user_id,
        kind=version.kind,
        proposed_by=version.proposed_by,
        created_at=version.created_at,
        updated_at=version.updated_at,
    )


class SQLAlchemyContractRepository(IContractRepository):
    """No ``tenant_id =`` predicate anywhere: row-level security shows a tenant only the
    contracts it is a party to, and ``FOR UPDATE`` skips rows the policy hides."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_for_participant(self, contract_id: uuid.UUID) -> Contract | None:
        row = (
            await self._session.execute(select(ContractModel).where(ContractModel.id == contract_id))
        ).scalar_one_or_none()
        return _to_domain(row) if row else None

    async def get_for_update_participant(self, contract_id: uuid.UUID) -> Contract | None:
        row = (
            await self._session.execute(
                select(ContractModel)
                .where(ContractModel.id == contract_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        return _to_domain(row) if row else None

    async def list_for_participant(
        self, *, limit: int, offset: int, state: ContractState | None = None
    ) -> list[Contract]:
        statement = select(ContractModel).where(_MINE).order_by(ContractModel.created_at.desc(), ContractModel.id)
        if state is not None:
            statement = statement.where(ContractModel.state == state.value)
        rows = (await self._session.execute(statement.limit(limit).offset(offset))).scalars().all()
        return [_to_domain(row) for row in rows]

    async def count_for_participant(self, *, state: ContractState | None = None) -> int:
        statement = select(func.count()).select_from(ContractModel).where(_MINE)
        if state is not None:
            statement = statement.where(ContractModel.state == state.value)
        return int((await self._session.execute(statement)).scalar_one())

    async def list_held_by_seller(self) -> list[Contract]:
        statement = (
            select(ContractModel)
            .where(
                ContractModel.seller_tenant_id == _CALLER,
                ContractModel.state.in_(
                    (ContractState.OFFERED.value, ContractState.NEGOTIATING.value, ContractState.ACCEPTED.value)
                ),
                ContractModel.locked_listing_id.is_not(None),
            )
            .order_by(ContractModel.id)  # one lock order, so two sweeps cannot deadlock
        )
        rows = (await self._session.execute(statement)).scalars().all()
        return [_to_domain(row) for row in rows]

    async def list_versions(self, contract_id: uuid.UUID) -> list[ContractVersion]:
        rows = (
            await self._session.execute(
                select(ContractVersionModel)
                .where(ContractVersionModel.contract_id == contract_id)
                .order_by(ContractVersionModel.version_number)
            )
        ).scalars()
        return [
            ContractVersion(
                id=row.id,
                created_at=row.created_at,
                updated_at=row.updated_at,
                contract_id=row.contract_id,
                version_number=row.version_number,
                terms=terms_from_json(row.terms),
                created_by_user_id=row.created_by_user_id,
                change_reason=row.change_reason,
                status=row.status,
                approved_by_user_id=row.approved_by_user_id,
                kind=row.kind,
                proposed_by=row.proposed_by,
            )
            for row in rows
        ]

    async def list_disputed(self, *, limit: int, offset: int) -> list[Contract]:
        """Open disputes, oldest first. Only the platform scope sees other tenants' rows."""
        statement = (
            select(ContractModel)
            .where(ContractModel.state == ContractState.DISPUTED.value)
            .order_by(ContractModel.disputed_at, ContractModel.id)
        )
        rows = (await self._session.execute(statement.limit(limit).offset(offset))).scalars().all()
        return [_to_domain(row) for row in rows]

    async def save(self, contract: Contract) -> None:
        row = await self._session.get(ContractModel, contract.id)
        if row is None:
            self._session.add(
                ContractModel(
                    id=contract.id,
                    buyer_tenant_id=contract.buyer_tenant_id,
                    seller_tenant_id=contract.seller_tenant_id,
                    creator_tenant_id=contract.creator_tenant_id,
                    initiated_by=contract.initiated_by.value,
                    created_by_user_id=contract.created_by_user_id,
                    buyer_name=contract.buyer_name,
                    seller_name=contract.seller_name,
                    state=contract.state.value,
                    current_version=contract.current_version,
                    terms=terms_to_json(contract.active_terms),
                    locked_listing_id=contract.locked_listing_id,
                    locked_at=contract.locked_at,
                    created_at=contract.created_at,
                    updated_at=contract.updated_at,
                )
            )
            await self._session.flush()  # the versions' composite FK needs the parent first
            for version in contract.versions:
                self._session.add(_version_row(contract, version))
        else:  # parties and initiator are immutable (a trigger enforces it); never written here
            row.state = contract.state.value
            row.current_version = contract.current_version
            row.terms = terms_to_json(contract.active_terms)
            row.locked_listing_id = contract.locked_listing_id
            row.locked_at = contract.locked_at
            row.updated_at = contract.updated_at
            row.proposed_by = contract.proposed_by.value if contract.proposed_by else None
            pending = contract.pending
            row.pending_terms = terms_to_json(pending.terms) if pending else None
            row.pending_by = pending.by.value if pending else None
            row.pending_reason = pending.reason if pending else None
            for version in contract.new_versions:
                self._session.add(_version_row(contract, version))
            contract.new_versions.clear()
            if contract.state is ContractState.DISPUTED and row.disputed_at is None:
                row.disputed_at = contract.updated_at  # opens the row to the platform scope
        await self._session.flush()
