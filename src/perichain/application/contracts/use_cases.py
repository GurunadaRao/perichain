from __future__ import annotations

import uuid

from perichain.application.contracts.audit import audit_chain_context
from perichain.application.contracts.dto import (
    AcceptContractCommand,
    AmendContractCommand,
    ContractPage,
    ContractResult,
    CreateContractCommand,
    TransitionContractCommand,
    to_domain_terms,
)
from perichain.application.identity.audit import record_audit_event
from perichain.application.ports.identity import IAuditSink
from perichain.application.ports.inventory import IInventoryLockPort
from perichain.application.ports.repositories import IContractRepository
from perichain.domain.common.events import AuditAction
from perichain.domain.common.exceptions import EntityNotFoundException, InvariantViolationException
from perichain.domain.contracts.aggregate import Contract
from perichain.domain.contracts.state_machine import ContractState


def _require_found(contract: Contract | None, contract_id: uuid.UUID) -> Contract:
    if contract is None:
        raise EntityNotFoundException("Contract", contract_id)
    return contract


def _require_participant(contract: Contract, actor_id: uuid.UUID) -> None:
    if not contract.is_participant(actor_id):
        # Non-enumerable within the tenant: same 404 as a missing contract.
        raise EntityNotFoundException("Contract", contract.id)


def _validate_pagination(limit: int, offset: int) -> None:
    if not 1 <= limit <= 100:
        raise InvariantViolationException(
            "Limit must be between 1 and 100.",
            details=[{"field": "limit", "issue": "Invalid pagination limit."}],
        )
    if offset < 0:
        raise InvariantViolationException(
            "Offset cannot be negative.",
            details=[{"field": "offset", "issue": "Invalid pagination offset."}],
        )


class CreateContractUseCase:
    """Drafts a contract with validated SLA terms, owned by the acting tenant."""

    def __init__(self, *, contracts: IContractRepository, audit: IAuditSink) -> None:
        self._contracts = contracts
        self._audit = audit

    async def execute(
        self, *, tenant_id: uuid.UUID, actor_user_id: uuid.UUID, command: CreateContractCommand
    ) -> ContractResult:
        contract = Contract(
            tenant_id=tenant_id,
            buyer_id=actor_user_id,
            seller_id=command.seller_id,
            active_terms=to_domain_terms(command.terms),
        )
        await self._contracts.save(contract)
        await record_audit_event(
            self._audit,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            action=AuditAction.CONTRACT_CREATED,
            entity_type="Contract",
            entity_id=contract.id,
            payload={"version": contract.current_version, "state": contract.state.value},
        )
        return ContractResult.from_entity(contract)


class OfferContractUseCase:
    """Buyer offers a draft to the seller; repeated offers are idempotent."""

    def __init__(self, *, contracts: IContractRepository, audit: IAuditSink) -> None:
        self._contracts = contracts
        self._audit = audit

    async def execute(
        self, *, tenant_id: uuid.UUID, actor_user_id: uuid.UUID, contract_id: uuid.UUID
    ) -> ContractResult:
        contract = _require_found(await self._contracts.get_for_update(tenant_id, contract_id), contract_id)
        _require_participant(contract, actor_user_id)
        if contract.state is ContractState.OFFERED:
            return ContractResult.from_entity(contract)

        chain = await audit_chain_context(self._audit, tenant_id)
        event = contract.offer(
            actor_user_id=actor_user_id,
            correlation_id=chain.correlation_id,
            previous_hash=chain.previous_hash,
            sequence=chain.sequence,
        )
        await self._audit.append(event)
        await self._contracts.save(contract)
        return ContractResult.from_entity(contract)


class AcceptContractUseCase:
    """Seller signs an offered contract and reserves the referenced batch.

    The aggregate row is locked for the transaction and the inventory adapter is
    idempotent, so concurrent or repeated accepts produce one reservation and one
    audit event.
    """

    def __init__(
        self,
        *,
        contracts: IContractRepository,
        audit: IAuditSink,
        inventory: IInventoryLockPort,
    ) -> None:
        self._contracts = contracts
        self._audit = audit
        self._inventory = inventory

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        contract_id: uuid.UUID,
        command: AcceptContractCommand,
    ) -> ContractResult:
        contract = _require_found(await self._contracts.get_for_update(tenant_id, contract_id), contract_id)
        _require_participant(contract, actor_user_id)

        # Idempotency short-circuit: no second lock and no duplicate audit event.
        if contract.state is ContractState.ACCEPTED and contract.locked_batch_id == command.batch_id:
            return ContractResult.from_entity(contract)
        if contract.state is not ContractState.OFFERED:
            raise InvariantViolationException(
                f"Contract must be OFFERED before acceptance (current state: {contract.state.value}).",
                code="CONTRACT_NOT_OFFERED",
                details=[{"field": "state", "issue": "Contract is not offered."}],
            )
        if actor_user_id != contract.seller_id:
            raise InvariantViolationException(
                "Only the contract seller can accept this contract.",
                code="NOT_CONTRACT_SELLER",
                details=[{"field": "actor", "issue": "Actor is not the contract seller."}],
            )

        await self._inventory.lock_batch(
            tenant_id=tenant_id,
            contract_id=contract.id,
            batch_id=command.batch_id,
            quantity_kg=float(contract.active_terms.quantity_kg),
        )

        chain = await audit_chain_context(self._audit, tenant_id)
        event = contract.accept(
            actor_user_id=actor_user_id,
            batch_id=command.batch_id,
            correlation_id=chain.correlation_id,
            previous_hash=chain.previous_hash,
            sequence=chain.sequence,
        )
        await self._audit.append(event)
        await self._contracts.save(contract)
        return ContractResult.from_entity(contract)


class ProposeAmendmentUseCase:
    """Records a PENDING version; the counterparty must approve before it is active."""

    def __init__(self, *, contracts: IContractRepository, audit: IAuditSink) -> None:
        self._contracts = contracts
        self._audit = audit

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        contract_id: uuid.UUID,
        command: AmendContractCommand,
    ) -> ContractResult:
        contract = _require_found(await self._contracts.get_for_update(tenant_id, contract_id), contract_id)
        _require_participant(contract, actor_user_id)
        version = contract.propose_amendment(to_domain_terms(command.terms), actor_user_id, command.reason)
        await self._contracts.save(contract)
        await record_audit_event(
            self._audit,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            action=AuditAction.CONTRACT_AMENDED,
            entity_type="Contract",
            entity_id=contract.id,
            payload={"version": version.version_number, "status": "PENDING"},
        )
        return ContractResult.from_entity(contract)


class ApproveAmendmentUseCase:
    """Counterparty approval activates a pending version (bilateral amendment)."""

    def __init__(self, *, contracts: IContractRepository, audit: IAuditSink) -> None:
        self._contracts = contracts
        self._audit = audit

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        contract_id: uuid.UUID,
        version_number: int,
    ) -> ContractResult:
        contract = _require_found(await self._contracts.get_for_update(tenant_id, contract_id), contract_id)
        _require_participant(contract, actor_user_id)
        version = contract.approve_amendment(version_number, actor_user_id)
        await self._contracts.save(contract)
        await record_audit_event(
            self._audit,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            action=AuditAction.CONTRACT_AMENDED,
            entity_type="Contract",
            entity_id=contract.id,
            payload={"version": version.version_number, "status": "ACTIVE"},
        )
        return ContractResult.from_entity(contract)


class TransitionContractUseCase:
    """Operational transitions (in transit, fulfil, breach, cancel, settle)."""

    _DELEGATED_STATES = frozenset(
        {ContractState.DRAFT, ContractState.NEGOTIATING, ContractState.OFFERED, ContractState.ACCEPTED}
    )

    def __init__(self, *, contracts: IContractRepository, audit: IAuditSink) -> None:
        self._contracts = contracts
        self._audit = audit

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        contract_id: uuid.UUID,
        command: TransitionContractCommand,
    ) -> ContractResult:
        if command.target_state in self._DELEGATED_STATES:
            raise InvariantViolationException(
                "This state has a dedicated workflow endpoint.",
                code="USE_DEDICATED_TRANSITION",
                details=[{"field": "target_state", "issue": "Unsupported operational transition."}],
            )
        contract = _require_found(await self._contracts.get_for_update(tenant_id, contract_id), contract_id)
        _require_participant(contract, actor_user_id)
        if contract.state is command.target_state:
            return ContractResult.from_entity(contract)

        chain = await audit_chain_context(self._audit, tenant_id)
        event = contract.transition_to(
            command.target_state,
            actor_user_id=actor_user_id,
            correlation_id=chain.correlation_id,
            previous_hash=chain.previous_hash,
            sequence=chain.sequence,
            reason=command.reason,
        )
        await self._audit.append(event)
        await self._contracts.save(contract)
        return ContractResult.from_entity(contract)


class GetContractUseCase:
    def __init__(self, *, contracts: IContractRepository) -> None:
        self._contracts = contracts

    async def execute(
        self, *, tenant_id: uuid.UUID, actor_user_id: uuid.UUID, contract_id: uuid.UUID
    ) -> ContractResult:
        contract = _require_found(await self._contracts.get_by_id(tenant_id, contract_id), contract_id)
        _require_participant(contract, actor_user_id)
        return ContractResult.from_entity(contract)


class ListContractsUseCase:
    def __init__(self, *, contracts: IContractRepository) -> None:
        self._contracts = contracts

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        limit: int,
        offset: int,
        state: ContractState | None = None,
    ) -> ContractPage:
        _validate_pagination(limit, offset)
        items = await self._contracts.list_for_participant(
            tenant_id, actor_user_id, limit=limit, offset=offset, state=state
        )
        total = await self._contracts.count_for_participant(tenant_id, actor_user_id, state=state)
        return ContractPage(
            items=tuple(ContractResult.from_entity(contract) for contract in items),
            total=total,
            limit=limit,
            offset=offset,
        )


__all__ = [
    "AcceptContractUseCase",
    "ApproveAmendmentUseCase",
    "CreateContractUseCase",
    "GetContractUseCase",
    "ListContractsUseCase",
    "OfferContractUseCase",
    "ProposeAmendmentUseCase",
    "TransitionContractUseCase",
]
