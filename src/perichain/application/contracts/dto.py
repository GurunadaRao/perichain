from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from perichain.application.shipments.use_cases import ProofView
from perichain.domain.contracts.aggregate import Contract, Party
from perichain.domain.contracts.state_machine import ContractState
from perichain.domain.contracts.terms import ContractTerms


@dataclass(frozen=True, slots=True)
class ContractTermsCommand:
    """Framework-free transport of commercial terms into the domain."""

    commodity_name: str
    quantity_kg: float
    quality_grade: str
    price_per_kg: float
    currency: str
    temperature_min_c: float
    temperature_max_c: float
    pickup_latitude: float
    pickup_longitude: float
    delivery_latitude: float
    delivery_longitude: float
    delivery_window_start: datetime
    delivery_window_end: datetime
    penalty_per_hour_delay: float
    penalty_per_excursion_hour: float
    product_category: str


@dataclass(frozen=True, slots=True)
class CreateContractCommand:
    """``my_role`` is what the creator is in this deal; the counterparty is the other role."""

    my_role: Party
    counterparty_profile_id: uuid.UUID
    terms: ContractTermsCommand


@dataclass(frozen=True, slots=True)
class ContractActionCommand:
    """Offer, accept, reject or cancel. ``listing_id`` is only for a seller, who names the
    listing to reserve (when offering its own draft, or accepting a buyer's offer)."""

    listing_id: uuid.UUID | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ContractTermsResult:
    commodity_name: str
    quantity_kg: float
    quality_grade: str
    price_per_kg: float
    currency: str
    temperature_min_c: float
    temperature_max_c: float
    pickup_latitude: float
    pickup_longitude: float
    delivery_latitude: float
    delivery_longitude: float
    delivery_window_start: datetime
    delivery_window_end: datetime
    penalty_per_hour_delay: float
    penalty_per_excursion_hour: float
    product_category: str | None

    @classmethod
    def from_terms(cls, terms: ContractTerms) -> ContractTermsResult:
        return cls(
            product_category=terms.product_category,
            commodity_name=terms.commodity_name,
            quantity_kg=float(terms.quantity_kg),
            quality_grade=terms.quality_grade,
            price_per_kg=float(terms.price_per_kg.amount),
            currency=terms.price_per_kg.currency,
            temperature_min_c=terms.temperature_range.min_celsius,
            temperature_max_c=terms.temperature_range.max_celsius,
            pickup_latitude=terms.pickup_location.latitude,
            pickup_longitude=terms.pickup_location.longitude,
            delivery_latitude=terms.delivery_location.latitude,
            delivery_longitude=terms.delivery_location.longitude,
            delivery_window_start=terms.delivery_window_start,
            delivery_window_end=terms.delivery_window_end,
            penalty_per_hour_delay=float(terms.penalty_per_hour_delay.amount),
            penalty_per_excursion_hour=float(terms.penalty_per_excursion_hour.amount),
        )


@dataclass(frozen=True, slots=True)
class PendingAmendmentView:
    terms: ContractTermsResult
    proposed_by: str
    reason: str


@dataclass(frozen=True, slots=True)
class ContractVersionView:
    version_number: int
    kind: str  # INITIAL, COUNTER or AMENDMENT
    proposed_by: str | None
    change_reason: str
    terms: ContractTermsResult
    created_at: datetime


def awaiting_party(contract: Contract) -> Party | None:
    """Whose move it is, so a screen can say so. None when nothing waits on a party."""
    if contract.state is ContractState.DRAFT:
        return contract.initiated_by
    if contract.state in (ContractState.OFFERED, ContractState.NEGOTIATING):
        return Party.BUYER if contract.proposer is Party.SELLER else Party.SELLER
    if contract.state is ContractState.ACCEPTED and contract.pending is not None:
        return Party.BUYER if contract.pending.by is Party.SELLER else Party.SELLER
    return None


@dataclass(frozen=True, slots=True)
class ContractResult:
    """A contract as one party sees it. The counterparty's private ids are left out."""

    id: uuid.UUID
    buyer_tenant_id: uuid.UUID
    seller_tenant_id: uuid.UUID
    buyer_name: str
    seller_name: str
    initiated_by: str
    my_role: str
    state: str
    current_version: int
    terms: ContractTermsResult
    locked_listing_id: uuid.UUID | None  # the seller's own listing; hidden from the buyer
    locked_at: datetime | None
    created_at: datetime
    updated_at: datetime
    awaiting_party: str | None = None
    pending_amendment: PendingAmendmentView | None = None

    @classmethod
    def from_entity(cls, contract: Contract, viewer_tenant_id: uuid.UUID) -> ContractResult:
        role = contract.party_of(viewer_tenant_id)
        assert role is not None, "callers check participation first"
        waiting = awaiting_party(contract)
        pending = contract.pending
        return cls(
            awaiting_party=waiting.value if waiting else None,
            pending_amendment=PendingAmendmentView(
                terms=ContractTermsResult.from_terms(pending.terms),
                proposed_by=pending.by.value,
                reason=pending.reason,
            )
            if pending
            else None,
            id=contract.id,
            buyer_tenant_id=contract.buyer_tenant_id,
            seller_tenant_id=contract.seller_tenant_id,
            buyer_name=contract.buyer_name,
            seller_name=contract.seller_name,
            initiated_by=contract.initiated_by.value,
            my_role=role.value,
            state=contract.state.value,
            current_version=contract.current_version,
            terms=ContractTermsResult.from_terms(contract.active_terms),
            locked_listing_id=contract.locked_listing_id if role is Party.SELLER else None,
            locked_at=contract.locked_at,
            created_at=contract.created_at,
            updated_at=contract.updated_at,
        )


@dataclass(frozen=True, slots=True)
class DisputeResult:
    """An open dispute as the platform admin sees it."""

    id: uuid.UUID
    buyer_name: str
    seller_name: str
    commodity_name: str
    quantity_kg: float
    raised_by: str
    reason: str
    proof: ProofView | None = None


@dataclass(frozen=True, slots=True)
class ContractPage:
    items: tuple[ContractResult, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class ContractEventView:
    """Allow-list of an event for the API: no user ids, correlation ids or raw payload."""

    seq: int
    action: str
    party: str  # BUYER or SELLER, never a tenant or user id
    occurred_at: datetime | None
    version: int | None
    state: str | None


@dataclass(frozen=True, slots=True)
class ContractEventList:
    items: tuple[ContractEventView, ...]
    chain_valid: bool


def to_domain_terms(command: ContractTermsCommand) -> ContractTerms:
    """Converts validated application data into the domain value object."""
    from perichain.domain.common.value_objects import GeoCoordinates, Money, TemperatureRange

    return ContractTerms(
        product_category=command.product_category.strip().upper(),
        commodity_name=command.commodity_name,
        quantity_kg=Decimal(str(command.quantity_kg)),
        quality_grade=command.quality_grade,
        price_per_kg=Money(amount=Decimal(str(command.price_per_kg)), currency=command.currency),
        temperature_range=TemperatureRange(
            min_celsius=command.temperature_min_c, max_celsius=command.temperature_max_c
        ),
        pickup_location=GeoCoordinates(
            latitude=command.pickup_latitude, longitude=command.pickup_longitude
        ),
        delivery_location=GeoCoordinates(
            latitude=command.delivery_latitude, longitude=command.delivery_longitude
        ),
        delivery_window_start=command.delivery_window_start,
        delivery_window_end=command.delivery_window_end,
        penalty_per_hour_delay=Money(
            amount=Decimal(str(command.penalty_per_hour_delay)), currency=command.currency
        ),
        penalty_per_excursion_hour=Money(
            amount=Decimal(str(command.penalty_per_excursion_hour)), currency=command.currency
        ),
    )
