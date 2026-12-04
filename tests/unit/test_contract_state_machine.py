import pytest
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from perichain.domain.common.exceptions import (
    InvalidStateTransitionException,
    InvariantViolationException,
)
from perichain.domain.common.value_objects import GeoCoordinates, Money, TemperatureRange
from perichain.domain.contracts.aggregate import Contract
from perichain.domain.contracts.state_machine import ContractState, ContractStateMachine
from perichain.domain.contracts.terms import ContractTerms


def create_dummy_terms() -> ContractTerms:
    now = datetime.now(timezone.utc)
    return ContractTerms(
        commodity_name="Grade A Tomatoes",
        quantity_kg=Decimal("1000.00"),
        quality_grade="GRADE_A",
        price_per_kg=Money(amount=Decimal("1.50"), currency="USD"),
        temperature_range=TemperatureRange(min_celsius=4.0, max_celsius=8.0),
        pickup_location=GeoCoordinates(latitude=16.5062, longitude=80.6480),
        delivery_location=GeoCoordinates(latitude=17.3850, longitude=78.4867),
        delivery_window_start=now + timedelta(days=1),
        delivery_window_end=now + timedelta(days=2),
        penalty_per_hour_delay=Money(amount=Decimal("20.00"), currency="USD"),
        penalty_per_excursion_hour=Money(amount=Decimal("50.00"), currency="USD"),
    )


def test_valid_contract_transitions():
    buyer_id = uuid.uuid4()
    seller_id = uuid.uuid4()
    tenant_id = uuid.uuid4()
    terms = create_dummy_terms()

    contract = Contract(
        tenant_id=tenant_id,
        buyer_id=buyer_id,
        seller_id=seller_id,
        active_terms=terms,
    )
    assert contract.state == ContractState.DRAFT
    assert contract.current_version == 1

    # DRAFT -> NEGOTIATING
    contract.transition_to(ContractState.NEGOTIATING)
    assert contract.state == ContractState.NEGOTIATING

    # NEGOTIATING -> ACTIVE
    contract.transition_to(ContractState.ACTIVE)
    assert contract.state == ContractState.ACTIVE

    # ACTIVE -> IN_TRANSIT
    contract.transition_to(ContractState.IN_TRANSIT)
    assert contract.state == ContractState.IN_TRANSIT

    # IN_TRANSIT -> DELIVERED
    contract.transition_to(ContractState.DELIVERED)
    assert contract.state == ContractState.DELIVERED

    # DELIVERED -> SETTLED
    contract.transition_to(ContractState.SETTLED)
    assert contract.state == ContractState.SETTLED


def test_invalid_contract_transition_raises_exception():
    buyer_id = uuid.uuid4()
    seller_id = uuid.uuid4()
    tenant_id = uuid.uuid4()
    terms = create_dummy_terms()

    contract = Contract(
        tenant_id=tenant_id,
        buyer_id=buyer_id,
        seller_id=seller_id,
        active_terms=terms,
    )

    # Attempting DRAFT -> DELIVERED directly should fail
    with pytest.raises(InvalidStateTransitionException) as exc_info:
        contract.transition_to(ContractState.DELIVERED)

    assert exc_info.value.code == "INVALID_STATE_TRANSITION"
    assert "Cannot transition Contract from state 'DRAFT' to 'DELIVERED'" in str(exc_info.value)


def test_contract_same_buyer_and_seller_invariants():
    same_id = uuid.uuid4()
    terms = create_dummy_terms()

    with pytest.raises(InvariantViolationException) as exc_info:
        Contract(
            tenant_id=uuid.uuid4(),
            buyer_id=same_id,
            seller_id=same_id,
            active_terms=terms,
        )
    assert "Buyer and seller cannot be the same entity" in str(exc_info.value)

