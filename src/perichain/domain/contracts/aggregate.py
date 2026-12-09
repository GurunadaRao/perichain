from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum

from perichain.domain.common.entity import BaseEntity
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.contracts.events import ContractEvent, EventHead
from perichain.domain.contracts.state_machine import ContractState, ContractStateMachine
from perichain.domain.contracts.terms import ContractTerms, ContractVersion


class Party(str, Enum):
    BUYER = "BUYER"
    SELLER = "SELLER"


@dataclass(kw_only=True)
class Contract(BaseEntity):
    """A supply contract between two businesses (tenants).

    Every actor check compares the actor's *tenant* to a party. Who may do what depends
    on who started the contract (``initiated_by``): the initiating party offers, the other
    party accepts or rejects, and either may cancel until the goods move.

    ``creator_tenant_id`` is the tenant that created the row, kept distinct from the
    row-level-security tenant so the two can never be mistaken for each other.
    Every state change returns a ``ContractEvent`` for the contract's own hash chain.
    """

    buyer_tenant_id: uuid.UUID
    seller_tenant_id: uuid.UUID
    creator_tenant_id: uuid.UUID
    initiated_by: Party
    created_by_user_id: uuid.UUID
    buyer_name: str
    seller_name: str
    active_terms: ContractTerms
    state: ContractState = ContractState.DRAFT
    current_version: int = 1
    versions: list[ContractVersion] = field(default_factory=list)
    locked_listing_id: uuid.UUID | None = None
    locked_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.buyer_tenant_id == self.seller_tenant_id:
            raise InvariantViolationException("Buyer and seller cannot be the same business.")
        starter = self.buyer_tenant_id if self.initiated_by is Party.BUYER else self.seller_tenant_id
        if self.creator_tenant_id != starter:
            raise InvariantViolationException("The creator must be the initiating party.")
        if not self.buyer_name.strip() or not self.seller_name.strip():
            raise InvariantViolationException("Both party names are required.")
        if not self.versions:
            self.versions.append(
                ContractVersion(
                    contract_id=self.id,
                    version_number=1,
                    terms=self.active_terms,
                    created_by_user_id=self.created_by_user_id,
                    change_reason="Initial contract creation",
                    status="ACTIVE",
                )
            )

    # ------------------------------------------------------------------
    # Parties
    # ------------------------------------------------------------------
    def party_of(self, tenant_id: uuid.UUID) -> Party | None:
        if tenant_id == self.buyer_tenant_id:
            return Party.BUYER
        if tenant_id == self.seller_tenant_id:
            return Party.SELLER
        return None

    def _party(self, tenant_id: uuid.UUID) -> Party:
        party = self.party_of(tenant_id)
        if party is None:  # use cases answer 404 first; this guards direct domain use
            raise InvariantViolationException("Not a party to this contract.", code="NOT_CONTRACT_PARTY")
        return party

    # ------------------------------------------------------------------
    # Events and transitions
    # ------------------------------------------------------------------
    def _event(
        self,
        action: str,
        *,
        actor_tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        head: EventHead,
        previous: ContractState | None,
        reason: str | None = None,
    ) -> ContractEvent:
        payload: dict[str, str | int | float | bool | None] = {
            "version": self.current_version,
            "state": self.state.value,
        }
        if previous is not None:
            payload["from_state"] = previous.value
        if reason:
            payload["reason"] = reason[:256]
        return ContractEvent.create(
            contract_id=self.id,
            head=head,
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            action=action,
            payload=payload,
            buyer_tenant_id=self.buyer_tenant_id,
            seller_tenant_id=self.seller_tenant_id,
        )

    def created(self, *, actor_user_id: uuid.UUID, head: EventHead) -> ContractEvent:
        """The first link of the chain, minted when the draft is stored."""
        return self._event(
            "CREATED",
            actor_tenant_id=self.creator_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            previous=None,
        )

    def transition_to(
        self,
        new_state: ContractState,
        *,
        action: str,
        actor_tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        head: EventHead,
        reason: str | None = None,
    ) -> ContractEvent:
        """Validates and applies a transition, returning the event that records it."""
        ContractStateMachine.validate_transition(self.state, new_state)
        previous = self.state
        self.state = new_state
        self.updated_at = datetime.now(UTC)
        return self._event(
            action,
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            previous=previous,
            reason=reason,
        )

    def _require_state(self, expected: ContractState) -> None:
        if self.state is not expected:
            raise InvariantViolationException(
                f"Contract must be {expected.value} (current state: {self.state.value}).",
                code=f"CONTRACT_NOT_{expected.value}",
                details=[{"field": "state", "issue": f"Contract is not {expected.value.lower()}."}],
            )

    def _require_initiator(self, tenant_id: uuid.UUID) -> None:
        if self._party(tenant_id) is not self.initiated_by:
            raise InvariantViolationException(
                "Only the party that started this contract can offer it.",
                code="NOT_CONTRACT_INITIATOR",
                details=[{"field": "actor", "issue": "Actor did not initiate the contract."}],
            )

    def _require_counterparty(self, tenant_id: uuid.UUID) -> None:
        if self._party(tenant_id) is self.initiated_by:
            raise InvariantViolationException(
                "Only the other party can respond to this offer.",
                code="NOT_CONTRACT_COUNTERPARTY",
                details=[{"field": "actor", "issue": "Actor initiated the contract."}],
            )

    def _require_party(self, tenant_id: uuid.UUID, party: Party) -> None:
        if self._party(tenant_id) is not party:
            raise InvariantViolationException(
                f"Only the {party.value.lower()} can do this.",
                code=f"NOT_CONTRACT_{party.value}",
                details=[{"field": "actor", "issue": f"Actor is not the {party.value.lower()}."}],
            )

    def _lock(self, listing_id: uuid.UUID) -> None:
        self.locked_listing_id = listing_id
        self.locked_at = datetime.now(UTC)

    def offer(
        self,
        *,
        actor_tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        head: EventHead,
        listing_id: uuid.UUID | None = None,
    ) -> ContractEvent:
        """The initiating party sends the draft. A seller names the listing it will reserve."""
        self._require_initiator(actor_tenant_id)
        self._require_state(ContractState.DRAFT)
        if listing_id is not None:
            self._lock(listing_id)
        return self.transition_to(
            ContractState.OFFERED,
            action="OFFERED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
        )

    def accept(
        self,
        *,
        actor_tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        head: EventHead,
        listing_id: uuid.UUID | None = None,
    ) -> ContractEvent:
        """The other party signs. A seller accepting a buyer's offer names the listing to reserve."""
        self._require_counterparty(actor_tenant_id)
        self._require_state(ContractState.OFFERED)
        if listing_id is not None:
            self._lock(listing_id)
        return self.transition_to(
            ContractState.ACCEPTED,
            action="ACCEPTED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
        )

    def reject(
        self, *, actor_tenant_id: uuid.UUID, actor_user_id: uuid.UUID, head: EventHead, reason: str | None = None
    ) -> ContractEvent:
        self._require_counterparty(actor_tenant_id)
        self._require_state(ContractState.OFFERED)
        return self.transition_to(
            ContractState.CANCELLED,
            action="REJECTED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            reason=reason,
        )

    def cancel(
        self, *, actor_tenant_id: uuid.UUID, actor_user_id: uuid.UUID, head: EventHead, reason: str | None = None
    ) -> ContractEvent:
        """Either party, while the contract is a draft, offered or accepted (state machine decides)."""
        self._party(actor_tenant_id)
        if self.state is ContractState.DISPUTED:  # a party cannot walk away from a dispute
            raise InvariantViolationException("A disputed contract is closed by the platform.")
        # Both parties see the action: EXPIRED says the stock hold ended because the window passed.
        lapsed = self.locked_listing_id is not None and self.is_expired()
        return self.transition_to(
            ContractState.CANCELLED,
            action="EXPIRED" if lapsed else "CANCELLED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            reason=reason,
        )

    def ship(self, *, actor_tenant_id: uuid.UUID, actor_user_id: uuid.UUID, head: EventHead) -> ContractEvent:
        """The seller hands the goods over. No cancelling after this."""
        self._require_party(actor_tenant_id, Party.SELLER)
        self._require_state(ContractState.ACCEPTED)
        return self.transition_to(
            ContractState.IN_TRANSIT,
            action="SHIPPED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
        )

    def receive(self, *, actor_tenant_id: uuid.UUID, actor_user_id: uuid.UUID, head: EventHead) -> ContractEvent:
        """The buyer confirms the goods arrived, which completes the contract."""
        self._require_party(actor_tenant_id, Party.BUYER)
        self._require_state(ContractState.IN_TRANSIT)
        return self.transition_to(
            ContractState.FULFILLED,
            action="RECEIVED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
        )

    def accept_by_lapse(
        self, *, actor_tenant_id: uuid.UUID, actor_user_id: uuid.UUID, head: EventHead
    ) -> ContractEvent:
        """The buyer's inspection window closed unanswered. Recorded as its own action, with
        whichever party's request noticed it as the actor."""
        self._party(actor_tenant_id)
        self._require_state(ContractState.IN_TRANSIT)
        return self.transition_to(
            ContractState.FULFILLED,
            action="AUTO_ACCEPTED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
        )

    def dispute(
        self, *, actor_tenant_id: uuid.UUID, actor_user_id: uuid.UUID, head: EventHead, reason: str
    ) -> ContractEvent:
        """Either party, once the goods have left: they did not arrive, or not as agreed."""
        self._party(actor_tenant_id)
        self._require_state(ContractState.IN_TRANSIT)
        if not reason.strip():
            raise InvariantViolationException("Say what went wrong.")
        return self.transition_to(
            ContractState.DISPUTED,
            action="DISPUTED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            reason=reason.strip(),
        )

    def resolve(
        self,
        outcome: ContractState,
        *,
        actor_tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        head: EventHead,
        note: str,
    ) -> ContractEvent:
        """The platform closes a dispute. Callers must have checked the admin permission."""
        self._require_state(ContractState.DISPUTED)
        if outcome not in (ContractState.FULFILLED, ContractState.BREACHED):
            raise InvariantViolationException("A dispute ends as FULFILLED or BREACHED.")
        return self.transition_to(
            outcome,
            action="RESOLVED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            reason=note,
        )

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    def is_expired(self, *, at: datetime | None = None) -> bool:
        return self.active_terms.is_expired(at=at)
