"""Phase 6 on real PostgreSQL: the in-app centre, derived from the contract and shipment events."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from tests.helpers import ADMIN_EMAIL, ADMIN_PASSWORD
from tests.integration.test_contracts_integration import (
    Actor,
    _act,
    _count,
    _create,
    _shipment,
    _stock,
    _terms,
    _world,
)
from tests.integration.test_registration_review_integration import _login
from tests.integration.test_shipments_integration import _accepted, _carrier, _ok, _proof

pytestmark = pytest.mark.integration
V1 = "/api/v1"


async def _feed(client: httpx.AsyncClient, who: Actor) -> list[dict[str, Any]]:
    r = await client.get(f"{V1}/notifications", headers=who.headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _actions(client: httpx.AsyncClient, who: Actor) -> list[str]:
    """Newest first, as the feed returns them."""
    return [n["action"] for n in await _feed(client, who)]


async def _unread(client: httpx.AsyncClient, who: Actor) -> int:
    r = await client.get(f"{V1}/notifications/unread-count", headers=who.headers)
    assert r.status_code == 200, r.text
    return r.json()["unread"]


async def _pending(client: httpx.AsyncClient, who: Actor) -> list[dict[str, Any]]:
    r = await client.get(f"{V1}/notifications/pending", headers=who.headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _pending_kinds(client: httpx.AsyncClient, who: Actor) -> list[str]:
    return [p["kind"] for p in await _pending(client, who)]


async def _read(client: httpx.AsyncClient, who: Actor) -> None:
    assert (await client.post(f"{V1}/notifications/read", headers=who.headers)).status_code == 204


@pytest.mark.asyncio
async def test_a_negotiation_reaches_the_other_party_and_waits_until_answered(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller", "outsider")
    buyer, seller, outsider = w["buyer"], w["seller"], w["outsider"]
    await _stock(client, seller)
    listing = str(seller.listing)

    cid = (await _create(client, buyer, seller, "BUYER"))["id"]
    assert await _actions(client, seller) == []  # a draft is private to its author
    await _act(client, buyer, cid, "offer")

    # The seller is told, with the buyer's name; the buyer is not told of its own act.
    first = (await _feed(client, seller))[0]
    assert (first["action"], first["actor_role"], first["actor_name"]) == ("OFFERED", "BUYER", "Buyer Ltd")
    assert first["text"] == "Buyer Ltd sent an offer" and first["unread"] is True
    assert first["contract_id"] == cid and first["kind"] == "CONTRACT"
    assert await _actions(client, buyer) == [] and await _unread(client, buyer) == 0
    assert await _unread(client, seller) == 1
    assert await _pending_kinds(client, seller) == ["ANSWER_OFFER"]
    assert await _pending_kinds(client, buyer) == []

    # A stranger sees nothing at all.
    assert await _actions(client, outsider) == [] and await _unread(client, outsider) == 0
    assert await _pending(client, outsider) == []

    # Reading is the tenant's own: the buyer marking read does not touch the seller's marker.
    await _read(client, buyer)
    assert await _unread(client, seller) == 1
    assert await _count(db_env, "SELECT count(*) FROM notification_cursors", seller.tenant) == 0
    await _read(client, seller)
    assert await _unread(client, seller) == 0
    assert [n["unread"] for n in await _feed(client, seller)] == [False]
    assert await _count(db_env, "SELECT count(*) FROM notification_cursors", seller.tenant) == 1
    assert await _count(db_env, "SELECT count(*) FROM notification_cursors", buyer.tenant) == 1

    # The seller's counter turns the wait over to the buyer.
    counter = await client.post(
        f"{V1}/contracts/{cid}/counter",
        json={"terms": _terms(80), "listing_id": listing, "reason": "Only 80 spare"},
        headers=seller.headers,
    )
    assert counter.status_code == 200, counter.text
    assert (await _actions(client, buyer))[0] == "COUNTERED" and await _unread(client, buyer) == 1
    assert "Only 80 spare" not in str(await _feed(client, buyer))  # reasons stay private
    assert await _pending_kinds(client, buyer) == ["ANSWER_COUNTER"]
    assert await _pending_kinds(client, seller) == []

    assert (await _act(client, buyer, cid, "accept")).status_code == 200
    assert (await _actions(client, seller))[0] == "ACCEPTED"
    assert await _pending_kinds(client, buyer) == []

    # An amendment waits for the other party, then is gone.
    amend = await client.post(
        f"{V1}/contracts/{cid}/amendments",
        json={"terms": _terms(70), "reason": "Smaller truck"},
        headers=buyer.headers,
    )
    assert amend.status_code == 200, amend.text
    assert await _pending_kinds(client, seller) == ["APPROVE_AMENDMENT"]
    assert (await _actions(client, seller))[0] == "AMENDMENT_PROPOSED"
    approved = await client.post(f"{V1}/contracts/{cid}/amendments/approve", headers=seller.headers)
    assert approved.status_code == 200, approved.text
    assert await _pending_kinds(client, seller) == []
    assert (await _actions(client, buyer))[0] == "AMENDED"
    assert (await _feed(client, buyer))[0]["text"] == "Seller Ltd approved the amendment; the new terms apply"

    # Paging walks the feed without repeating or dropping items.
    everything = await _feed(client, seller)
    paged: list[dict[str, Any]] = []
    for offset in range(0, len(everything), 2):
        page = await client.get(f"{V1}/notifications?limit=2&offset={offset}", headers=seller.headers)
        paged += page.json()
    assert [n["id"] for n in paged] == [n["id"] for n in everything]


@pytest.mark.asyncio
async def test_a_delivery_reaches_carrier_and_buyer_and_ends_in_settlement(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    truck = await _carrier(db_env)
    await _stock(client, seller, "100")
    cid = await _accepted(client, buyer, seller)
    sid = await _shipment(client, seller, cid)
    carrier_id = (await client.get(f"{V1}/carriers", headers=seller.headers)).json()[0]["profile_id"]
    await _ok(client, seller, sid, "assign", {"carrier_profile_id": carrier_id})

    # The carrier is told it was chosen, and never learns the contract.
    assert await _pending_kinds(client, truck) == ["SHIPMENT_ASSIGNED"]
    assert (await _pending(client, truck))[0]["contract_id"] is None
    assert (await _pending(client, truck))[0]["shipment_id"] == sid
    assert (await _actions(client, buyer))[0] == "ASSIGNED"

    await _ok(client, seller, sid, "pickup")
    for verb in ("depart", "arrive"):
        await _ok(client, truck, sid, verb)
    await _ok(client, truck, sid, "deliver")
    assert await _pending_kinds(client, truck) == []

    # The carrier hears of the seller's acts only: its own stops and deliveries are not echoed.
    carrier_feed = await _feed(client, truck)
    assert [n["action"] for n in carrier_feed] == ["PICKED_UP", "ASSIGNED"]
    assert all(n["contract_id"] is None and n["kind"] == "SHIPMENT" for n in carrier_feed)
    assert cid not in str(carrier_feed)
    for who in (buyer, seller):
        assert not {"DEPARTED", "ARRIVED", "CHECKPOINT"} & set(await _actions(client, who))
    assert (await _actions(client, buyer))[:2] == ["DELIVERED", "PICKED_UP"]
    assert (await _actions(client, seller))[0] == "DELIVERED"  # the carrier's act reaches the seller too

    # The buyer must inspect, and sees the deadline.
    inspect = [p for p in await _pending(client, buyer) if p["kind"] == "INSPECT_DELIVERY"]
    assert len(inspect) == 1 and inspect[0]["deadline"] is not None and inspect[0]["shipment_id"] == sid
    proof = await client.post(f"{V1}/shipments/{sid}/proof", json=_proof(), headers=buyer.headers)
    assert proof.status_code == 200, proof.text

    # Fulfilled: each side confirms payment once, and the item leaves as it does.
    assert await _pending_kinds(client, buyer) == ["CONFIRM_PAYMENT"]
    assert await _pending_kinds(client, seller) == ["CONFIRM_PAYMENT"]
    assert (await client.post(f"{V1}/contracts/{cid}/settlement", headers=seller.headers)).status_code == 200
    assert await _pending_kinds(client, seller) == []
    assert await _pending_kinds(client, buyer) == ["CONFIRM_PAYMENT"]
    assert (await _actions(client, buyer))[0] == "PAYMENT_RECEIVED"
    assert (await client.post(f"{V1}/contracts/{cid}/settlement", headers=buyer.headers)).status_code == 200
    assert await _pending_kinds(client, buyer) == []
    assert "SETTLED" in await _actions(client, seller)


@pytest.mark.asyncio
async def test_a_dispute_is_told_to_the_carrier_and_the_platform_is_named(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    truck = await _carrier(db_env)
    await _stock(client, seller, "100")
    cid = await _accepted(client, buyer, seller)
    sid = await _shipment(client, seller, cid)
    carrier_id = (await client.get(f"{V1}/carriers", headers=seller.headers)).json()[0]["profile_id"]
    await _ok(client, seller, sid, "assign", {"carrier_profile_id": carrier_id})
    await _ok(client, seller, sid, "pickup")

    assert (await _act(client, buyer, cid, "dispute", reason="Goods damaged")).status_code == 200
    # Each side hears of it once. The carrier cannot read the contract, so it hears from the
    # shipment; the buyer, who raised it, hears nothing of its own act.
    assert (await _actions(client, seller))[0] == "DISPUTED"
    assert (await _actions(client, seller)).count("DISPUTED") == 1
    assert (await _feed(client, truck))[0]["action"] == "DISPUTED"
    assert "Goods damaged" not in str(await _feed(client, seller)) + str(await _feed(client, truck))

    admin = await _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    resolved = await client.post(
        f"{V1}/admin/disputes/{cid}/resolve",
        json={"outcome": "FULFILLED", "note": "Photos show it fine"},
        headers=admin,
    )
    assert resolved.status_code == 200, resolved.text
    top = (await _feed(client, buyer))[0]
    assert (top["action"], top["actor_role"]) == ("RESOLVED", "PLATFORM")
    assert top["text"] == "The platform resolved the dispute"
    assert (await _actions(client, seller)).count("RESOLVED") == 1  # the shipment's twin event is suppressed
    assert (await _feed(client, truck))[0]["actor_role"] == "PLATFORM"


@pytest.mark.asyncio
async def test_a_suspended_business_can_still_read_its_inbox(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)
    cid = (await _create(client, buyer, seller, "BUYER"))["id"]
    await _act(client, buyer, cid, "offer")

    admin = await _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    r = await client.post(
        f"{V1}/admin/businesses/{seller.tenant}/suspend", json={"reason": "Under review"}, headers=admin
    )
    assert r.status_code == 200, r.text
    assert (await _actions(client, seller))[0] == "OFFERED"
    assert await _pending_kinds(client, seller) == ["ANSWER_OFFER"]
    await _read(client, seller)
    assert await _unread(client, seller) == 0
