from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from perichain.domain.contracts.aggregate import Contract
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


@dataclass(frozen=True, slots=True)
class CreateContractCommand:
    seller_id: uuid.UUID
    terms: ContractTermsCommand


@dataclass(frozen=True, slots=True)
class AcceptContractCommand:
    batch_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class AmendContractCommand:
    terms: ContractTermsCommand
    reason: str


@dataclass(frozen=True, slots=True)
class TransitionContractCommand:
    target_state: ContractState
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

    @classmethod
    def from_terms(cls, terms: ContractTerms) -> "ContractTermsResult":
        return cls(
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
class ContractResult:
    id: uuid.UUID
    tenant_id: uuid.UUID
    buyer_id: uuid.UUID
    seller_id: uuid.UUID
    state: str
    current_version: int
    pending_version: int | None
    terms: ContractTermsResult
    locked_batch_id: uuid.UUID | None
    locked_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_entity(cls, contract: Contract) -> "ContractResult":
        return cls(
            id=contract.id,
            tenant_id=contract.tenant_id,
            buyer_id=contract.buyer_id,
            seller_id=contract.seller_id,
            state=contract.state.value,
            current_version=contract.current_version,
            pending_version=next(
                (v.version_number for v in contract.versions if v.status == "PENDING"), None
            ),
            terms=ContractTermsResult.from_terms(contract.active_terms),
            locked_batch_id=contract.locked_batch_id,
            locked_at=contract.locked_at,
            created_at=contract.created_at,
            updated_at=contract.updated_at,
        )


@dataclass(frozen=True, slots=True)
class ContractPage:
    items: tuple[ContractResult, ...]
    total: int
    limit: int
    offset: int


def to_domain_terms(command: ContractTermsCommand) -> ContractTerms:
    """Converts validated application data into the domain value object."""
    from perichain.domain.common.value_objects import GeoCoordinates, Money, TemperatureRange

    return ContractTerms(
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
