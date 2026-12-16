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


#: Versions allowed during negotiation; after the last one the only moves are accept or reject.
MAX_NEGOTIATION_VERSIONS = 5


@dataclass(frozen=True)
class PendingAmendment:
    """New terms one party proposed after acceptance, waiting for the other to approve."""

    terms: ContractTerms
    by: Party
    reason: str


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
    #: Who sent the latest version; None means the initiator (no counter yet).
    proposed_by: Party | None = None
    pending: PendingAmendment | None = None
    #: Versions made since the contract was loaded, for the repository to insert.
    new_versions: list[ContractVersion] = field(default_factory=list)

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
        source: str | None = None,
    ) -> ContractEvent:
        payload: dict[str, str | int | float | bool | None] = {
            "version": self.current_version,
            "state": self.state.value,
        }
        if previous is not None:
            payload["from_state"] = previous.value
        if reason:
            payload["reason"] = reason[:256]
        if source:  # set when no person acted, so an audit can tell
            payload["source"] = source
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
        source: str | None = None,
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
            source=source,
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

    @property
    def proposer(self) -> Party:
        """The party whose version is on the table; only the other one may answer it."""
        return self.proposed_by or self.initiated_by

    def _require_counterparty(self, tenant_id: uuid.UUID) -> None:
        if self._party(tenant_id) is self.proposer:
            raise InvariantViolationException(
                "Only the other party can respond to this offer.",
                code="NOT_CONTRACT_COUNTERPARTY",
                details=[{"field": "actor", "issue": "Actor sent the latest version."}],
            )

    def _require_open_offer(self) -> None:
        if self.state not in (ContractState.OFFERED, ContractState.NEGOTIATING):
            raise InvariantViolationException(
                f"Contract must be OFFERED or NEGOTIATING (current state: {self.state.value}).",
                code="CONTRACT_NOT_OFFERED",  # the code clients already know
                details=[{"field": "state", "issue": "Contract has no open offer."}],
            )

    def _require_revision(self, terms: ContractTerms) -> None:
        """A counter or amendment may change the deal, not what it is about."""
        old = self.active_terms
        if terms.product_category != old.product_category:
            raise InvariantViolationException(
                "The product cannot change.",
                details=[{"field": "product_category", "issue": "Must stay the same."}],
            )
        if terms.price_per_kg.currency != old.price_per_kg.currency:
            raise InvariantViolationException(
                "The currency cannot change.",
                details=[{"field": "currency", "issue": "Must stay the same."}],
            )
        if terms == old:
            raise InvariantViolationException("Change at least one term.")

    def _new_version(self, terms: ContractTerms, *, kind: str, by: Party, user_id: uuid.UUID, why: str) -> None:
        self.current_version += 1
        self.active_terms = terms
        self.new_versions.append(
            ContractVersion(
                contract_id=self.id,
                version_number=self.current_version,
                terms=terms,
                created_by_user_id=user_id,
                change_reason=why[:256] or kind.title(),
                status="ACTIVE",
                kind=kind,
                proposed_by=by.value,
            )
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
        self._require_open_offer()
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
        self._require_open_offer()
        return self.transition_to(
            ContractState.CANCELLED,
            action="REJECTED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            reason=reason,
        )

    def cancel(
        self,
        *,
        actor_tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        head: EventHead,
        reason: str | None = None,
        source: str | None = None,
    ) -> ContractEvent:
        """Either party, while the contract is a draft, offered or accepted (state machine decides)."""
        self._party(actor_tenant_id)
        if self.state is ContractState.DISPUTED:  # a party cannot walk away from a dispute
            raise InvariantViolationException("A disputed contract is closed by the platform.")
        # Both parties see the action: EXPIRED says the stock hold ended because the window passed.
        lapsed = self.locked_listing_id is not None and self.is_expired()
        self.pending = None
        return self.transition_to(
            ContractState.CANCELLED,
            action="EXPIRED" if lapsed else "CANCELLED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            reason=reason,
            source=source,
        )

    def ship(self, *, actor_tenant_id: uuid.UUID, actor_user_id: uuid.UUID, head: EventHead) -> ContractEvent:
        """The seller hands the goods over. No cancelling after this."""
        self._require_party(actor_tenant_id, Party.SELLER)
        self._require_state(ContractState.ACCEPTED)
        self.pending = None  # goods are moving: the terms are frozen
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
        self,
        *,
        actor_tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        head: EventHead,
        source: str | None = None,
    ) -> ContractEvent:
        """The buyer's inspection window closed unanswered. Recorded as its own action, with
        the worker (as the buyer) or whichever party's request noticed it first as the actor."""
        self._party(actor_tenant_id)
        self._require_state(ContractState.IN_TRANSIT)
        return self.transition_to(
            ContractState.FULFILLED,
            action="AUTO_ACCEPTED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            source=source,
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
    # Negotiation: the party who did not send the latest version may answer with new terms
    # ------------------------------------------------------------------
    def counter(
        self,
        terms: ContractTerms,
        *,
        actor_tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        head: EventHead,
        note: str | None = None,
        listing_id: uuid.UUID | None = None,
    ) -> ContractEvent:
        """A seller's counter holds stock for the new terms (it names the listing); a buyer's
        counter drops any hold, which the use case releases."""
        self._require_counterparty(actor_tenant_id)
        self._require_open_offer()
        if self.current_version >= MAX_NEGOTIATION_VERSIONS:
            raise InvariantViolationException(
                f"Negotiation is limited to {MAX_NEGOTIATION_VERSIONS} versions: accept or reject.",
                code="NEGOTIATION_LIMIT",
            )
        self._require_revision(terms)
        party = self._party(actor_tenant_id)
        if party is Party.SELLER:
            if listing_id is not None:
                self._lock(listing_id)
        else:
            self.locked_listing_id = None
            self.locked_at = None
        self._new_version(terms, kind="COUNTER", by=party, user_id=actor_user_id, why=note or "")
        self.proposed_by = party
        return self.transition_to(
            ContractState.NEGOTIATING,
            action="COUNTERED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            reason=note,
        )

    # ------------------------------------------------------------------
    # Amendments: after acceptance, before pickup, both parties must agree
    # ------------------------------------------------------------------
    def propose_amendment(
        self,
        terms: ContractTerms,
        *,
        actor_tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        head: EventHead,
        reason: str,
    ) -> ContractEvent:
        party = self._party(actor_tenant_id)
        self._require_state(ContractState.ACCEPTED)
        if self.pending is not None:
            raise InvariantViolationException(
                "An amendment is already waiting for an answer.", code="AMENDMENT_PENDING"
            )
        if not reason.strip():
            raise InvariantViolationException("Say why the terms should change.")
        self._require_revision(terms)
        self.pending = PendingAmendment(terms=terms, by=party, reason=reason.strip()[:256])
        self.updated_at = datetime.now(UTC)
        return self._event(
            "AMENDMENT_PROPOSED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            previous=None,
            reason=self.pending.reason,
        )

    def _require_pending(self) -> PendingAmendment:
        self._require_state(ContractState.ACCEPTED)
        if self.pending is None:
            raise InvariantViolationException("No amendment is waiting.", code="NO_AMENDMENT")
        return self.pending

    def approve_amendment(
        self, *, actor_tenant_id: uuid.UUID, actor_user_id: uuid.UUID, head: EventHead
    ) -> ContractEvent:
        party = self._party(actor_tenant_id)
        pending = self._require_pending()
        if party is pending.by:
            raise InvariantViolationException(
                "The other party must approve your amendment.", code="NOT_CONTRACT_COUNTERPARTY"
            )
        self._new_version(
            pending.terms, kind="AMENDMENT", by=pending.by, user_id=actor_user_id, why=pending.reason
        )
        self.pending = None
        self.updated_at = datetime.now(UTC)
        return self._event(
            "AMENDED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            previous=None,
        )

    def close_amendment(
        self, *, actor_tenant_id: uuid.UUID, actor_user_id: uuid.UUID, head: EventHead
    ) -> ContractEvent:
        """The other party declines, or the proposer withdraws."""
        party = self._party(actor_tenant_id)
        pending = self._require_pending()
        self.pending = None
        self.updated_at = datetime.now(UTC)
        return self._event(
            "AMENDMENT_WITHDRAWN" if party is pending.by else "AMENDMENT_DECLINED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            previous=None,
        )

    # ------------------------------------------------------------------
    # Settlement: both parties confirm the payment happened outside the platform
    # ------------------------------------------------------------------
    def confirm_payment(
        self, *, actor_tenant_id: uuid.UUID, actor_user_id: uuid.UUID, head: EventHead
    ) -> ContractEvent:
        """The seller records payment received, the buyer payment sent."""
        party = self._party(actor_tenant_id)
        self._require_state(ContractState.FULFILLED)
        return self._event(
            "PAYMENT_RECEIVED" if party is Party.SELLER else "PAYMENT_SENT",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
            previous=None,
        )

    def settle(
        self, *, actor_tenant_id: uuid.UUID, actor_user_id: uuid.UUID, head: EventHead
    ) -> ContractEvent:
        self._party(actor_tenant_id)
        return self.transition_to(
            ContractState.SETTLED,
            action="SETTLED",
            actor_tenant_id=actor_tenant_id,
            actor_user_id=actor_user_id,
            head=head,
        )

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    def is_expired(self, *, at: datetime | None = None) -> bool:
        return self.active_terms.is_expired(at=at)
