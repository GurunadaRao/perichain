from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.ports.completion import IComplianceRepository, ISettlementRepository
from perichain.domain.contracts.aggregate import Party
from perichain.domain.contracts.compliance import ComplianceReport
from perichain.infrastructure.database.models import (
    ContractComplianceModel,
    ContractSettlementModel,
)


class SQLAlchemyComplianceRepository(IComplianceRepository):
    """Row-level security shows a report to the two parties, and to the platform only while
    the contract is disputed."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self, report: ComplianceReport, *, buyer_tenant_id: uuid.UUID, seller_tenant_id: uuid.UUID
    ) -> None:
        await self._session.execute(
            pg_insert(ContractComplianceModel)
            .values(
                contract_id=report.contract_id,
                buyer_tenant_id=buyer_tenant_id,
                seller_tenant_id=seller_tenant_id,
                basis=report.basis,
                delay_hours=report.delay_hours,
                contracted_kg=report.contracted_kg,
                received_kg=report.received_kg,
                contracted_grade=report.contracted_grade,
                received_grade=report.received_grade,
                grade_matches=report.grade_matches,
                temperature_status=report.temperature_status,
                currency=report.currency,
                gross=report.gross,
                penalty=report.penalty,
                amount_due=report.amount_due,
            )
            .on_conflict_do_nothing(index_elements=["contract_id"])
        )

    async def get(self, contract_id: uuid.UUID) -> ComplianceReport | None:
        row = (
            await self._session.execute(
                select(ContractComplianceModel).where(ContractComplianceModel.contract_id == contract_id)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return ComplianceReport(
            contract_id=row.contract_id,
            basis=row.basis,
            delay_hours=row.delay_hours,
            contracted_kg=row.contracted_kg,
            received_kg=row.received_kg,
            contracted_grade=row.contracted_grade,
            received_grade=row.received_grade,
            grade_matches=row.grade_matches,
            temperature_status=row.temperature_status,
            currency=row.currency,
            gross=row.gross,
            penalty=row.penalty,
            amount_due=row.amount_due,
            created_at=row.created_at,
        )


class SQLAlchemySettlementRepository(ISettlementRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self,
        contract_id: uuid.UUID,
        party: Party,
        *,
        buyer_tenant_id: uuid.UUID,
        seller_tenant_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> bool:
        inserted = await self._session.execute(
            pg_insert(ContractSettlementModel)
            .values(
                contract_id=contract_id,
                party=party.value,
                buyer_tenant_id=buyer_tenant_id,
                seller_tenant_id=seller_tenant_id,
                confirmed_by_user_id=user_id,
            )
            .on_conflict_do_nothing(index_elements=["contract_id", "party"])
            .returning(ContractSettlementModel.party)
        )
        return inserted.scalar_one_or_none() is not None

    async def parties(self, contract_id: uuid.UUID) -> set[Party]:
        rows = await self._session.execute(
            select(ContractSettlementModel.party).where(ContractSettlementModel.contract_id == contract_id)
        )
        return {Party(value) for value in rows.scalars()}
