from __future__ import annotations

import uuid
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.ports.repositories import IContractEventLog
from perichain.domain.contracts.events import ContractEvent, EventHead, Payload
from perichain.infrastructure.database.models import ContractEventModel


class SQLAlchemyContractEventLog(IContractEventLog):
    """Insert-only per-contract chain. ``seq`` and ``prev_hash`` come from the contract row
    lock the caller already holds, so appends for one contract never interleave."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def head(self, contract_id: uuid.UUID) -> EventHead:
        row = (
            await self._session.execute(
                select(ContractEventModel.seq, ContractEventModel.hash)
                .where(ContractEventModel.contract_id == contract_id)
                .order_by(ContractEventModel.seq.desc())
                .limit(1)
            )
        ).first()
        return EventHead() if row is None else EventHead(seq=row.seq, hash=row.hash)

    async def append(self, event: ContractEvent) -> None:
        self._session.add(
            ContractEventModel(
                id=uuid.uuid4(),
                contract_id=event.contract_id,
                seq=event.seq,
                prev_hash=event.prev_hash,
                hash=event.hash,
                actor_tenant_id=event.actor_tenant_id,
                actor_user_id=event.actor_user_id,
                action=event.action,
                payload=dict(event.payload),
                buyer_tenant_id=event.buyer_tenant_id,
                seller_tenant_id=event.seller_tenant_id,
            )
        )
        await self._session.flush()

    async def list_for_contract(self, contract_id: uuid.UUID) -> list[ContractEvent]:
        rows = (
            await self._session.execute(
                select(ContractEventModel)
                .where(ContractEventModel.contract_id == contract_id)
                .order_by(ContractEventModel.seq)
            )
        ).scalars().all()
        return [
            ContractEvent(
                contract_id=row.contract_id,
                seq=row.seq,
                prev_hash=row.prev_hash,
                hash=row.hash,
                actor_tenant_id=row.actor_tenant_id,
                actor_user_id=row.actor_user_id,
                action=row.action,
                payload=cast(Payload, dict(row.payload)),
                buyer_tenant_id=row.buyer_tenant_id,
                seller_tenant_id=row.seller_tenant_id,
                occurred_at=row.occurred_at,
            )
            for row in rows
        ]
