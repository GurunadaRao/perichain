from __future__ import annotations

import uuid
from typing import Protocol

from perichain.domain.contracts.aggregate import Party
from perichain.domain.contracts.compliance import ComplianceReport


class IComplianceRepository(Protocol):
    """One report per contract, written once and never changed."""

    async def add(self, report: ComplianceReport, *, buyer_tenant_id: uuid.UUID, seller_tenant_id: uuid.UUID) -> None:
        """A second report for the same contract is ignored."""
        ...

    async def get(self, contract_id: uuid.UUID) -> ComplianceReport | None: ...


class ISettlementRepository(Protocol):
    """Each party's confirmation that the payment happened outside the platform."""

    async def add(
        self,
        contract_id: uuid.UUID,
        party: Party,
        *,
        buyer_tenant_id: uuid.UUID,
        seller_tenant_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> bool:
        """True the first time this party confirms, False on a repeat."""
        ...

    async def parties(self, contract_id: uuid.UUID) -> set[Party]: ...
