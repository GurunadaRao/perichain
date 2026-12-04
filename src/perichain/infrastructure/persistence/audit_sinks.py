from __future__ import annotations

import uuid

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.ports.identity import IAuditSink
from perichain.domain.common.events import AuditAction, AuditEvent
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.infrastructure.database.models import AuditEventModel, AuditSequenceModel

GENESIS_HASH = "0" * 64


class InMemoryAuditSink(IAuditSink):
    """Append-only in-memory ledger with hash-chain verification (tests/dev)."""

    def __init__(self) -> None:
        self._last_hash: dict[uuid.UUID, str] = {}
        self._last_sequence: dict[uuid.UUID, int] = {}
        self._events: list[AuditEvent] = []

    async def chain_head(self, tenant_id: uuid.UUID) -> tuple[int, str]:
        return self._last_sequence.get(tenant_id, 0), self._last_hash.get(tenant_id, GENESIS_HASH)

    async def last_hash(self, tenant_id: uuid.UUID) -> str:
        return (await self.chain_head(tenant_id))[1]

    async def append(self, event: AuditEvent) -> None:
        if not event.verify_integrity():
            raise InvariantViolationException("Audit event hash verification failed.")
        sequence, previous_hash = await self.chain_head(event.tenant_id)
        if event.sequence != sequence + 1 or event.previous_hash != previous_hash:
            raise InvariantViolationException("Audit chain integrity violation.")
        self._events.append(event)
        self._last_sequence[event.tenant_id] = event.sequence
        self._last_hash[event.tenant_id] = event.hash

    @property
    def events(self) -> list[AuditEvent]:
        return list(self._events)


class SQLAlchemyAuditSink(IAuditSink):
    """Database-backed append-only audit ledger with per-tenant row locking."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def chain_head(self, tenant_id: uuid.UUID) -> tuple[int, str]:
        row = (
            await self._session.execute(
                select(AuditSequenceModel)
                .where(AuditSequenceModel.tenant_id == tenant_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if row is None:
            # Concurrent first appends converge on one row; the loser waits on the lock.
            await self._session.execute(
                pg_insert(AuditSequenceModel)
                .values(tenant_id=tenant_id, last_sequence=0, last_hash=GENESIS_HASH)
                .on_conflict_do_nothing()
            )
            row = (
                await self._session.execute(
                    select(AuditSequenceModel)
                    .where(AuditSequenceModel.tenant_id == tenant_id)
                    .with_for_update()
                )
            ).scalar_one()
        return int(row.last_sequence), str(row.last_hash)

    async def last_hash(self, tenant_id: uuid.UUID) -> str:
        return (await self.chain_head(tenant_id))[1]

    async def append(self, event: AuditEvent) -> None:
        if not event.verify_integrity():
            raise InvariantViolationException("Audit event hash verification failed.")

        sequence, previous_hash = await self.chain_head(event.tenant_id)
        if event.sequence != sequence + 1 or event.previous_hash != previous_hash:
            raise InvariantViolationException("Audit chain integrity violation.")

        self._session.add(
            AuditEventModel(
                event_id=event.event_id,
                tenant_id=event.tenant_id,
                sequence=event.sequence,
                actor_user_id=event.actor_user_id,
                action=event.action.value,
                entity_type=event.entity_type,
                entity_id=event.entity_id,
                correlation_id=event.correlation_id,
                occurred_at=event.occurred_at,
                previous_hash=event.previous_hash,
                payload=dict(event.payload),
                hash=event.hash,
            )
        )
        await self._session.execute(
            update(AuditSequenceModel)
            .where(AuditSequenceModel.tenant_id == event.tenant_id)
            .values(last_sequence=event.sequence, last_hash=event.hash)
        )
        await self._session.flush()


__all__ = ["GENESIS_HASH", "AuditAction", "InMemoryAuditSink", "SQLAlchemyAuditSink"]
