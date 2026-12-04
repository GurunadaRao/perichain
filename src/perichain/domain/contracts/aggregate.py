from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from perichain.domain.common.entity import BaseEntity
from perichain.domain.common.events import AuditAction, AuditEvent
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.contracts.state_machine import (
    TERMINAL_CONTRACT_STATES,
    ContractState,
    ContractStateMachine,
)
from perichain.domain.contracts.terms import ContractTerms, ContractVersion

_STATE_ACTIONS: dict[ContractState, AuditAction] = {
    ContractState.OFFERED: AuditAction.CONTRACT_OFFERED,
    ContractState.ACCEPTED: AuditAction.CONTRACT_ACCEPTED,
    ContractState.IN_TRANSIT: AuditAction.CONTRACT_IN_TRANSIT,
    ContractState.DELIVERED: AuditAction.CONTRACT_DELIVERED,
    ContractState.FULFILLED: AuditAction.CONTRACT_FULFILLED,
    ContractState.BREACHED: AuditAction.CONTRACT_BREACHED,
    ContractState.CANCELLED: AuditAction.CONTRACT_CANCELLED,
}


@dataclass(kw_only=True)
class Contract(BaseEntity):
    """Contract Aggregate Root enforcing invariants and deterministic transitions.

    The aggregate produces the immutable ``AuditEvent`` for every state change.
    Chain metadata (correlation id, predecessor hash, sequence) is supplied by the
    application layer; the aggregate itself stays free of infrastructure concerns.
    """

    tenant_id: uuid.UUID
    buyer_id: uuid.UUID
    seller_id: uuid.UUID
    state: ContractState = ContractState.DRAFT
    active_terms: ContractTerms
    current_version: int = 1
    versions: list[ContractVersion] = field(default_factory=list)
    locked_batch_id: uuid.UUID | None = None
    locked_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.buyer_id == self.seller_id:
            raise InvariantViolationException("Buyer and seller cannot be the same entity.")
        if self.active_terms.delivery_window_end <= self.active_terms.delivery_window_start:
            raise InvariantViolationException("Delivery window end must be strictly after delivery window start.")
        if not self.versions:
            initial_version = ContractVersion(
                contract_id=self.id,
                version_number=1,
                terms=self.active_terms,
                created_by_user_id=self.buyer_id,
                change_reason="Initial contract creation",
                status="ACTIVE",
            )
            self.versions.append(initial_version)

    # ------------------------------------------------------------------
    # State machine
    # ------------------------------------------------------------------
    def transition_to(
        self,
        new_state: ContractState,
        *,
        actor_user_id: uuid.UUID | None = None,
        correlation_id: str = "",
        previous_hash: str = "0" * 64,
        sequence: int = 1,
        reason: str | None = None,
    ) -> AuditEvent:
        """Validate and apply a transition, returning its immutable audit record."""
        ContractStateMachine.validate_transition(self.state, new_state)
        previous_state = self.state
        self.state = new_state
        self.updated_at = datetime.now(timezone.utc)

        payload: dict[str, str | int | float | bool | None] = {
            "from_state": previous_state.value,
            "to_state": new_state.value,
            "version": self.current_version,
        }
        if reason:
            payload["reason"] = reason[:256]
        if self.locked_batch_id is not None:
            payload["locked_batch_id"] = str(self.locked_batch_id)

        return AuditEvent.create(
            tenant_id=self.tenant_id,
            actor_user_id=actor_user_id,
            action=_STATE_ACTIONS.get(new_state, AuditAction.CONTRACT_STATE_CHANGED),
            entity_type="Contract",
            entity_id=self.id,
            correlation_id=correlation_id,
            previous_hash=previous_hash,
            payload=payload,
            sequence=sequence,
        )

    def offer(
        self,
        *,
        actor_user_id: uuid.UUID,
        correlation_id: str = "",
        previous_hash: str = "0" * 64,
        sequence: int = 1,
    ) -> AuditEvent:
        """Buyer offers the draft to the counterparty for signature."""
        if actor_user_id != self.buyer_id:
            raise InvariantViolationException(
                "Only the contract buyer can offer this contract.",
                code="NOT_CONTRACT_BUYER",
                details=[{"field": "actor", "issue": "Actor is not the contract buyer."}],
            )
        return self.transition_to(
            ContractState.OFFERED,
            actor_user_id=actor_user_id,
            correlation_id=correlation_id,
            previous_hash=previous_hash,
            sequence=sequence,
        )

    def accept(
        self,
        *,
        actor_user_id: uuid.UUID,
        batch_id: uuid.UUID,
        correlation_id: str = "",
        previous_hash: str = "0" * 64,
        sequence: int = 1,
    ) -> AuditEvent:
        """Seller signs the offer and reserves the referenced batch."""
        if actor_user_id != self.seller_id:
            raise InvariantViolationException(
                "Only the contract seller can accept this contract.",
                code="NOT_CONTRACT_SELLER",
                details=[{"field": "actor", "issue": "Actor is not the contract seller."}],
            )
        if self.state is not ContractState.OFFERED:
            raise InvariantViolationException(
                f"Contract must be OFFERED before acceptance (current state: {self.state.value}).",
                code="CONTRACT_NOT_OFFERED",
                details=[{"field": "state", "issue": "Contract is not offered."}],
            )
        self.locked_batch_id = batch_id
        self.locked_at = datetime.now(timezone.utc)
        return self.transition_to(
            ContractState.ACCEPTED,
            actor_user_id=actor_user_id,
            correlation_id=correlation_id,
            previous_hash=previous_hash,
            sequence=sequence,
            reason=f"Batch reserved: {batch_id}",
        )

    # ------------------------------------------------------------------
    # Bilateral amendments
    # ------------------------------------------------------------------
    def propose_amendment(self, new_terms: ContractTerms, author_id: uuid.UUID, reason: str) -> ContractVersion:
        """Proposes a PENDING version; active terms change only after approval."""
        if self.state in TERMINAL_CONTRACT_STATES:
            raise InvariantViolationException(f"Cannot amend a contract in terminal state '{self.state.value}'.")
        if author_id not in {self.buyer_id, self.seller_id}:
            raise InvariantViolationException(
                "Only a contract party can propose an amendment.",
                code="NOT_CONTRACT_PARTY",
                details=[{"field": "actor", "issue": "Actor is not a contract party."}],
            )
        if not reason.strip():
            raise InvariantViolationException(
                "An amendment reason is required.",
                details=[{"field": "reason", "issue": "Cannot be empty."}],
            )

        self.current_version += 1
        new_version = ContractVersion(
            contract_id=self.id,
            version_number=self.current_version,
            terms=new_terms,
            created_by_user_id=author_id,
            change_reason=reason.strip(),
            status="PENDING",
        )
        self.versions.append(new_version)
        self.updated_at = datetime.now(timezone.utc)
        return new_version

    def approve_amendment(self, version_number: int, approver_id: uuid.UUID) -> ContractVersion:
        """Counterparty approval activates a pending version (bilateral control)."""
        version = next((v for v in self.versions if v.version_number == version_number), None)
        if version is None:
            raise InvariantViolationException(
                "Amendment version was not found.",
                code="AMENDMENT_NOT_FOUND",
                details=[{"field": "version", "issue": "Unknown version."}],
            )
        if version.status != "PENDING":
            raise InvariantViolationException(
                "Amendment version is not awaiting approval.",
                code="AMENDMENT_NOT_PENDING",
                details=[{"field": "version", "issue": "Version is not pending."}],
            )
        if version.created_by_user_id not in {self.buyer_id, self.seller_id}:
            raise InvariantViolationException(
                "Amendment author is no longer a contract party.",
                code="AMENDMENT_INVALID_AUTHOR",
            )
        expected_approver = (
            self.seller_id if version.created_by_user_id == self.buyer_id else self.buyer_id
        )
        if approver_id != expected_approver:
            raise InvariantViolationException(
                "Only the counterparty can approve this amendment.",
                code="NOT_AMENDMENT_APPROVER",
                details=[{"field": "actor", "issue": "Actor is not the counterparty."}],
            )

        version.status = "ACTIVE"
        version.approved_by_user_id = approver_id
        self.active_terms = version.terms
        self.updated_at = datetime.now(timezone.utc)
        return version

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    def is_expired(self, *, at: datetime | None = None) -> bool:
        return self.active_terms.is_expired(at=at)

    def is_participant(self, participant_id: uuid.UUID) -> bool:
        return participant_id in {self.buyer_id, self.seller_id}
