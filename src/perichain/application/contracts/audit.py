from __future__ import annotations

import uuid
from dataclasses import dataclass

from perichain.application.common.context import current_correlation_id
from perichain.application.ports.identity import IAuditSink


@dataclass(frozen=True, slots=True)
class AuditChainContext:
    """Chain metadata captured immediately before a domain state transition."""

    previous_hash: str
    sequence: int
    correlation_id: str


async def audit_chain_context(sink: IAuditSink, tenant_id: uuid.UUID) -> AuditChainContext:
    """Reads the ledger head so the aggregate can mint the next immutable event."""
    sequence, previous_hash = await sink.chain_head(tenant_id)
    return AuditChainContext(
        previous_hash=previous_hash,
        sequence=sequence + 1,
        correlation_id=current_correlation_id(),
    )
