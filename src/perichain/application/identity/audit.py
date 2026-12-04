from __future__ import annotations

import uuid

from perichain.application.common.context import current_correlation_id
from perichain.application.ports.identity import IAuditSink
from perichain.domain.common.events import AuditAction, AuditEvent


async def record_audit_event(
    sink: IAuditSink,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    action: AuditAction,
    entity_type: str,
    entity_id: uuid.UUID | None,
    payload: dict[str, str | int | float | bool | None] | None = None,
) -> AuditEvent:
    """Builds a hash-chained audit event and appends it to the ledger.

    Centralizing this guarantees every use case emits the same immutable shape and
    that correlation/chain metadata is never forgotten.
    """
    sequence, previous_hash = await sink.chain_head(tenant_id)
    event = AuditEvent.create(
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        correlation_id=current_correlation_id(),
        previous_hash=previous_hash,
        payload=payload or {},
        sequence=sequence + 1,
    )
    await sink.append(event)
    return event
