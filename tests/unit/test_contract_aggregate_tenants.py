"""Phase 3 domain rules: who may do what, in both initiation directions, and the event chain."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from perichain.domain.common.exceptions import (
    InvalidStateTransitionException,
    InvariantViolationException,
)
from perichain.domain.common.value_objects import GeoCoordinates, Money, TemperatureRange
from perichain.domain.contracts.aggregate import Contract, Party
from perichain.domain.contracts.events import ContractEvent, EventHead, verify_chain
from perichain.domain.contracts.state_machine import ContractState
from perichain.domain.contracts.terms import ContractTerms


def terms() -> ContractTerms:
    now = datetime.now(UTC)
    return ContractTerms(
        commodity_name="Strawberries",
        quantity_kg=Decimal("100"),
        quality_grade="A",
        price_per_kg=Money(amount=Decimal("90"), currency="INR"),
        temperature_range=TemperatureRange(min_celsius=0.0, max_celsius=4.0),
        pickup_location=GeoCoordinates(latitude=16.5, longitude=80.6),
        delivery_location=GeoCoordinates(latitude=17.4, longitude=78.5),
        delivery_window_start=now + timedelta(days=1),
        delivery_window_end=now + timedelta(days=2),
        penalty_per_hour_delay=Money(amount=Decimal("10"), currency="INR"),
        penalty_per_excursion_hour=Money(amount=Decimal("20"), currency="INR"),
    )


@dataclass
class Deal:
    contract: Contract
    buyer: uuid.UUID
    seller: uuid.UUID
    user: uuid.UUID
    events: list[ContractEvent]

    @property
    def starter(self) -> uuid.UUID:
        return self.buyer if self.contract.initiated_by is Party.BUYER else self.seller

    @property
    def other(self) -> uuid.UUID:
        return self.seller if self.contract.initiated_by is Party.BUYER else self.buyer

    def head(self) -> EventHead:
        last = self.events[-1]
        return EventHead(seq=last.seq, hash=last.hash)

    def push(self, event: ContractEvent) -> ContractEvent:
        self.events.append(event)
        return event


def make(initiated_by: Party) -> Deal:
    buyer, seller, user = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    contract = Contract(
        buyer_tenant_id=buyer,
        seller_tenant_id=seller,
        creator_tenant_id=buyer if initiated_by is Party.BUYER else seller,
        initiated_by=initiated_by,
        created_by_user_id=user,
        buyer_name="Buyer Foods",
        seller_name="Seller Farms",
        active_terms=terms(),
    )
    deal = Deal(contract, buyer, seller, user, [])
    deal.push(contract.created(actor_user_id=user, head=EventHead()))
    return deal


BOTH = pytest.mark.parametrize("initiated_by", [Party.BUYER, Party.SELLER], ids=["buyer-led", "seller-led"])


def offer(d: Deal) -> ContractEvent:
    return d.push(d.contract.offer(actor_tenant_id=d.starter, actor_user_id=d.user, head=d.head()))


@BOTH
def test_only_the_initiating_party_offers(initiated_by: Party) -> None:
    d = make(initiated_by)
    with pytest.raises(InvariantViolationException) as refused:
        d.contract.offer(actor_tenant_id=d.other, actor_user_id=d.user, head=d.head())
    assert refused.value.code == "NOT_CONTRACT_INITIATOR"
    offer(d)
    assert d.contract.state is ContractState.OFFERED


@BOTH
def test_only_the_other_party_accepts(initiated_by: Party) -> None:
    d = make(initiated_by)
    with pytest.raises(InvariantViolationException) as early:  # still a draft
        d.contract.accept(actor_tenant_id=d.other, actor_user_id=d.user, head=d.head())
    assert early.value.code == "CONTRACT_NOT_OFFERED"
    offer(d)
    with pytest.raises(InvariantViolationException) as own:
        d.contract.accept(actor_tenant_id=d.starter, actor_user_id=d.user, head=d.head())
    assert own.value.code == "NOT_CONTRACT_COUNTERPARTY"
    d.push(d.contract.accept(actor_tenant_id=d.other, actor_user_id=d.user, head=d.head()))
    assert d.contract.state is ContractState.ACCEPTED


@BOTH
def test_only_the_other_party_rejects_and_it_cancels(initiated_by: Party) -> None:
    d = make(initiated_by)
    offer(d)
    with pytest.raises(InvariantViolationException):
        d.contract.reject(actor_tenant_id=d.starter, actor_user_id=d.user, head=d.head())
    event = d.push(d.contract.reject(actor_tenant_id=d.other, actor_user_id=d.user, head=d.head()))
    assert d.contract.state is ContractState.CANCELLED and event.action == "REJECTED"


@BOTH
@pytest.mark.parametrize("steps", ["draft", "offered", "accepted"])
@pytest.mark.parametrize("canceller", ["starter", "other"])
def test_either_party_cancels_until_the_goods_move(initiated_by: Party, steps: str, canceller: str) -> None:
    d = make(initiated_by)
    if steps in {"offered", "accepted"}:
        offer(d)
    if steps == "accepted":
        d.push(d.contract.accept(actor_tenant_id=d.other, actor_user_id=d.user, head=d.head()))
    who = d.starter if canceller == "starter" else d.other
    event = d.contract.cancel(actor_tenant_id=who, actor_user_id=d.user, head=d.head())
    assert d.contract.state is ContractState.CANCELLED and event.action == "CANCELLED"
    with pytest.raises(InvalidStateTransitionException):  # terminal
        d.contract.cancel(actor_tenant_id=who, actor_user_id=d.user, head=event_head(event))


def event_head(event: ContractEvent) -> EventHead:
    return EventHead(seq=event.seq, hash=event.hash)


@BOTH
def test_a_stranger_can_do_nothing(initiated_by: Party) -> None:
    d = make(initiated_by)
    stranger = uuid.uuid4()
    assert d.contract.party_of(stranger) is None
    for call in (d.contract.offer, d.contract.cancel):
        with pytest.raises(InvariantViolationException) as refused:
            call(actor_tenant_id=stranger, actor_user_id=d.user, head=d.head())
        assert refused.value.code == "NOT_CONTRACT_PARTY"


def test_seller_names_the_listing_it_reserves() -> None:
    seller_led = make(Party.SELLER)
    listing = uuid.uuid4()
    seller_led.push(
        seller_led.contract.offer(
            actor_tenant_id=seller_led.seller, actor_user_id=seller_led.user, head=seller_led.head(), listing_id=listing
        )
    )
    assert seller_led.contract.locked_listing_id == listing

    buyer_led = make(Party.BUYER)
    offer(buyer_led)
    assert buyer_led.contract.locked_listing_id is None
    buyer_led.push(
        buyer_led.contract.accept(
            actor_tenant_id=buyer_led.seller, actor_user_id=buyer_led.user, head=buyer_led.head(), listing_id=listing
        )
    )
    assert buyer_led.contract.locked_listing_id == listing


def test_construction_invariants() -> None:
    a, b, user = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    common = dict(created_by_user_id=user, buyer_name="B", seller_name="S", active_terms=terms())
    with pytest.raises(InvariantViolationException, match="same business"):
        Contract(buyer_tenant_id=a, seller_tenant_id=a, creator_tenant_id=a, initiated_by=Party.BUYER, **common)  # type: ignore[arg-type]
    with pytest.raises(InvariantViolationException, match="initiating party"):  # buyer-led but seller created it
        Contract(buyer_tenant_id=a, seller_tenant_id=b, creator_tenant_id=b, initiated_by=Party.BUYER, **common)  # type: ignore[arg-type]
    with pytest.raises(InvariantViolationException, match="names"):
        Contract(
            buyer_tenant_id=a, seller_tenant_id=b, creator_tenant_id=a, initiated_by=Party.BUYER,
            created_by_user_id=user, buyer_name=" ", seller_name="S", active_terms=terms(),
        )


def test_the_chain_verifies_and_every_tamper_is_caught() -> None:
    d = make(Party.BUYER)
    offer(d)
    d.push(d.contract.accept(actor_tenant_id=d.other, actor_user_id=d.user, head=d.head()))
    chain = d.events
    assert [e.seq for e in chain] == [1, 2, 3]
    assert [e.action for e in chain] == ["CREATED", "OFFERED", "ACCEPTED"]
    assert verify_chain(chain) and verify_chain([])

    edited = replace(chain[1], payload={**chain[1].payload, "state": "ACCEPTED"})
    assert not verify_chain([chain[0], edited, chain[2]])  # content changed
    assert not verify_chain([chain[0], chain[2]])  # an event removed (gap)
    assert not verify_chain([chain[1], chain[0], chain[2]])  # reordered
    assert not verify_chain(chain[1:])  # does not start at seq 1
    forged = replace(chain[2], prev_hash="f" * 64)
    assert not verify_chain([chain[0], chain[1], forged])  # broken link
    resealed = replace(chain[1], action="REJECTED")
    assert not verify_chain([chain[0], resealed, chain[2]])  # hash no longer matches


def test_event_hash_ignores_the_database_timestamp() -> None:
    d = make(Party.BUYER)
    stamped = replace(d.events[0], occurred_at=datetime.now(UTC))
    assert stamped.compute_hash() == d.events[0].hash and verify_chain([stamped])


@BOTH
def test_seller_ships_then_buyer_receives(initiated_by: Party) -> None:
    d = make(initiated_by)
    offer(d)
    d.push(d.contract.accept(actor_tenant_id=d.other, actor_user_id=d.user, head=d.head()))

    def act(step, tenant):  # type: ignore[no-untyped-def]
        return step(actor_tenant_id=tenant, actor_user_id=d.user, head=d.head())

    with pytest.raises(InvariantViolationException):
        act(d.contract.ship, d.buyer)
    with pytest.raises(InvariantViolationException):
        act(d.contract.receive, d.buyer)  # nothing has shipped yet
    d.push(act(d.contract.ship, d.seller))
    with pytest.raises(InvalidStateTransitionException):
        act(d.contract.cancel, d.buyer)  # too late to back out
    with pytest.raises(InvariantViolationException):
        act(d.contract.receive, d.seller)
    d.push(act(d.contract.receive, d.buyer))
    assert d.contract.state is ContractState.FULFILLED
    assert verify_chain(d.events)


def test_either_party_disputes_a_shipment_and_only_the_platform_closes_it() -> None:
    d = make(Party.BUYER)
    offer(d)

    def act(step, tenant, **extra):  # type: ignore[no-untyped-def]
        return step(actor_tenant_id=tenant, actor_user_id=d.user, head=d.head(), **extra)

    d.push(act(d.contract.accept, d.seller))
    with pytest.raises(InvariantViolationException):
        act(d.contract.dispute, d.buyer, reason="never came")  # not shipped yet
    d.push(act(d.contract.ship, d.seller))
    d.push(act(d.contract.dispute, d.buyer, reason="spoiled"))
    with pytest.raises(InvariantViolationException):
        act(d.contract.cancel, d.seller)
    with pytest.raises(InvariantViolationException):
        act(d.contract.receive, d.buyer)

    admin = uuid.uuid4()
    with pytest.raises(InvariantViolationException):
        d.contract.resolve(
            ContractState.CANCELLED, actor_tenant_id=admin, actor_user_id=d.user, head=d.head(), note="no"
        )
    d.push(
        d.contract.resolve(
            ContractState.BREACHED, actor_tenant_id=admin, actor_user_id=d.user, head=d.head(), note="photos"
        )
    )
    assert d.contract.state is ContractState.BREACHED
    assert verify_chain(d.events)


@pytest.mark.parametrize(("days_late", "action"), [(-1, "CANCELLED"), (1, "EXPIRED")])
def test_cancelling_a_held_contract_after_its_window_is_recorded_as_expired(days_late: int, action: str) -> None:
    d = make(Party.SELLER)
    d.push(
        d.contract.offer(
            actor_tenant_id=d.seller, actor_user_id=d.user, head=d.head(), listing_id=uuid.uuid4()
        )
    )
    end = datetime.now(UTC) - timedelta(days=days_late)
    d.contract.active_terms = replace(
        d.contract.active_terms, delivery_window_start=end - timedelta(days=1), delivery_window_end=end
    )
    event = d.push(d.contract.cancel(actor_tenant_id=d.seller, actor_user_id=d.user, head=d.head()))
    assert (event.action, d.contract.state) == (action, ContractState.CANCELLED)
    assert verify_chain(d.events)
