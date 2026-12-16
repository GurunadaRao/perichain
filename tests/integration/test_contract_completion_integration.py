"""Phase 5 on real PostgreSQL: counter-offers, amendments, compliance reports, settlement."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from tests.helpers import ADMIN_EMAIL, ADMIN_PASSWORD
from tests.integration.test_contracts_integration import (
    Actor,
    _act,
    _as_tenant,
    _count,
    _create,
    _listing,
    _shipment,
    _stock,
    _terms,
    _world,
)
from tests.integration.test_registration_review_integration import _login
from tests.integration.test_shipments_integration import (
    _accepted,
    _actions,
    _contract_state,
    _go,
    _ok,
    _proof,
)

pytestmark = pytest.mark.integration
V1 = "/api/v1"


async def _contract(client: httpx.AsyncClient, who: Actor, cid: str) -> dict[str, Any]:
    r = await client.get(f"{V1}/contracts/{cid}", headers=who.headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _post(client: httpx.AsyncClient, who: Actor, path: str, body: Any = None) -> httpx.Response:
    return await client.post(f"{V1}/contracts/{path}", json=body, headers=who.headers)


async def _counter(client: httpx.AsyncClient, who: Actor, cid: str, terms: dict, **body: Any) -> httpx.Response:
    return await _post(client, who, f"{cid}/counter", {"terms": terms, **body})


async def _amend(
    client: httpx.AsyncClient, who: Actor, cid: str, terms: dict, reason: str = "Market moved"
) -> httpx.Response:
    return await _post(client, who, f"{cid}/amendments", {"terms": terms, "reason": reason})


async def _reserved(client: httpx.AsyncClient, seller: Actor) -> str:
    return (await _listing(client, seller))["reserved_kg"]


async def _offered(client: httpx.AsyncClient, buyer: Actor, seller: Actor) -> str:
    cid = (await _create(client, buyer, seller, "BUYER"))["id"]
    assert (await _act(client, buyer, cid, "offer")).status_code == 200
    return cid


async def _accepted_late(client: httpx.AsyncClient, buyer: Actor, seller: Actor) -> str:
    """Accepted, with a delivery window that closed two days ago, so any delivery is late."""
    now = datetime.now(UTC)
    terms = {
        **_terms(100),
        "delivery_window_start": (now - timedelta(days=3)).isoformat(),
        "delivery_window_end": (now - timedelta(days=2)).isoformat(),
    }
    r = await client.post(
        f"{V1}/contracts",
        json={"my_role": "BUYER", "counterparty_profile_id": str(seller.profile), "terms": terms},
        headers=buyer.headers,
    )
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    await _act(client, buyer, cid, "offer")
    accepted = await _act(client, seller, cid, "accept", listing_id=str(seller.listing))
    assert accepted.status_code == 200, accepted.text
    return cid


async def _deliver(client: httpx.AsyncClient, seller: Actor, cid: str) -> str:
    """The seller carries the goods itself, through to delivery."""
    sid = await _shipment(client, seller, cid)
    await _ok(client, seller, sid, "assign", {"carrier": "SELLER"})
    for verb in ("pickup", "depart", "arrive", "deliver"):
        await _ok(client, seller, sid, verb)
    return sid


@pytest.mark.asyncio
async def test_a_deal_is_negotiated_by_counter_offers_up_to_a_limit(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller", "outsider")
    buyer, seller, outsider = w["buyer"], w["seller"], w["outsider"]
    await _stock(client, seller)
    listing = str(seller.listing)
    cid = await _offered(client, buyer, seller)
    assert (await _contract(client, seller, cid))["awaiting_party"] == "SELLER"

    # Whoever sent the version on the table cannot answer it.
    assert (await _counter(client, buyer, cid, _terms(80))).status_code == 400

    # The seller counters with less and holds that much.
    r = await _counter(client, seller, cid, _terms(80), listing_id=listing, reason="Only 80 spare")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["state"], body["current_version"], body["awaiting_party"]) == ("NEGOTIATING", 2, "BUYER")
    assert body["terms"]["quantity_kg"] == 80
    assert await _reserved(client, seller) == "80.000"
    assert (await _act(client, seller, cid, "accept", listing_id=listing)).status_code == 400  # its own version

    # The buyer's counter drops the hold: the seller has not agreed to it yet.
    v3 = _terms(60)
    assert (await _counter(client, buyer, cid, v3)).status_code == 200
    assert await _reserved(client, seller) == "0.000"

    # A counter must change something, and keep the product.
    assert (await _counter(client, seller, cid, v3, listing_id=listing)).status_code == 400
    grain = {**_terms(70), "product_category": "GRAIN"}
    assert (await _counter(client, seller, cid, grain, listing_id=listing)).status_code == 400
    assert (await _counter(client, seller, cid, _terms(70))).status_code == 400  # a seller must name a listing

    assert (await _counter(client, seller, cid, _terms(70), listing_id=listing)).status_code == 200  # v4
    assert (await _counter(client, buyer, cid, _terms(65))).status_code == 200  # v5
    limit = await _counter(client, seller, cid, _terms(66), listing_id=listing)
    assert limit.status_code == 400, limit.text  # five versions is the limit

    accepted = await _act(client, seller, cid, "accept", listing_id=listing)
    assert accepted.status_code == 200, accepted.text
    assert (accepted.json()["state"], accepted.json()["terms"]["quantity_kg"]) == ("ACCEPTED", 65)
    assert await _reserved(client, seller) == "65.000"

    versions = (await client.get(f"{V1}/contracts/{cid}/versions", headers=buyer.headers)).json()
    assert [v["kind"] for v in versions] == ["INITIAL", "COUNTER", "COUNTER", "COUNTER", "COUNTER"]
    assert [v["proposed_by"] for v in versions] == [None, "SELLER", "BUYER", "SELLER", "BUYER"]
    assert [v["terms"]["quantity_kg"] for v in versions] == [100, 80, 60, 70, 65]
    assert (await client.get(f"{V1}/contracts/{cid}/versions", headers=outsider.headers)).status_code == 404
    assert (await _counter(client, outsider, cid, _terms(10))).status_code == 404
    assert (await _actions(client, buyer, f"contracts/{cid}")).count("COUNTERED") == 4


@pytest.mark.asyncio
async def test_amendments_need_both_parties_and_stop_at_pickup(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)
    cid = await _accepted(client, buyer, seller)
    assert await _reserved(client, seller) == "100.000"

    r = await _amend(client, buyer, cid, _terms(150))
    assert r.status_code == 200, r.text
    assert r.json()["awaiting_party"] == "SELLER" and r.json()["pending_amendment"]["terms"]["quantity_kg"] == 150
    assert r.json()["current_version"] == 1 and r.json()["terms"]["quantity_kg"] == 100  # nothing changed yet
    assert (await _amend(client, seller, cid, _terms(120))).status_code == 400  # one at a time
    assert (await _post(client, buyer, f"{cid}/amendments/approve")).status_code == 400  # not its own
    declined = await _post(client, seller, f"{cid}/amendments/decline")
    assert declined.status_code == 200 and declined.json()["pending_amendment"] is None
    assert declined.json()["terms"]["quantity_kg"] == 100

    assert (await _amend(client, buyer, cid, _terms(150))).status_code == 200
    approved = await _post(client, seller, f"{cid}/amendments/approve")
    assert approved.status_code == 200, approved.text
    assert (approved.json()["current_version"], approved.json()["terms"]["quantity_kg"]) == (2, 150)
    assert await _reserved(client, seller) == "150.000"  # the seller's hold followed the quantity

    # A proposer can take its own amendment back; the product cannot change.
    assert (await _amend(client, seller, cid, _terms(190))).status_code == 200
    assert (await _post(client, seller, f"{cid}/amendments/withdraw")).json()["pending_amendment"] is None
    grain = {**_terms(150), "product_category": "GRAIN"}
    assert (await _amend(client, buyer, cid, grain)).status_code == 400
    assert (await _amend(client, buyer, cid, _terms(150), reason=" ")).status_code == 422

    # A buyer approving more than the seller holds cannot move the seller's stock; pickup checks it.
    assert (await _amend(client, seller, cid, _terms(600))).status_code == 200
    assert (await _post(client, buyer, f"{cid}/amendments/approve")).status_code == 200
    assert await _reserved(client, seller) == "150.000"
    sid = await _shipment(client, seller, cid)
    await _ok(client, seller, sid, "assign", {"carrier": "SELLER"})
    short = await _go(client, seller, sid, "pickup")
    assert short.status_code == 409, short.text  # 500 kg of stock against 600 contracted
    assert await _contract_state(client, buyer, cid) == "ACCEPTED"

    assert (await _amend(client, seller, cid, _terms(200))).status_code == 200
    assert (await _post(client, buyer, f"{cid}/amendments/approve")).status_code == 200
    await _ok(client, seller, sid, "pickup")
    mine = await _listing(client, seller)
    assert (mine["available_kg"], mine["reserved_kg"]) == ("300.000", "0.000")  # 200 left the listing

    # Goods are moving: the terms are frozen.
    assert (await _amend(client, buyer, cid, _terms(210))).status_code == 400
    actions = await _actions(client, buyer, f"contracts/{cid}")
    for expected in ("AMENDMENT_PROPOSED", "AMENDMENT_DECLINED", "AMENDED", "AMENDMENT_WITHDRAWN"):
        assert expected in actions


@pytest.mark.asyncio
async def test_a_late_short_delivery_gets_a_report_and_both_parties_settle(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller", "outsider")
    buyer, seller, outsider = w["buyer"], w["seller"], w["outsider"]
    await _stock(client, seller)
    cid = await _accepted_late(client, buyer, seller)
    sid = await _deliver(client, seller, cid)
    assert (await _go(client, buyer, sid, "proof", _proof(quantity_received_kg=90, received_grade="B"))).status_code == 200
    assert await _contract_state(client, buyer, cid) == "FULFILLED"

    shipment = (await client.get(f"{V1}/shipments/{sid}", headers=buyer.headers)).json()
    window_end = datetime.fromisoformat((await _contract(client, buyer, cid))["terms"]["delivery_window_end"])
    hours = math.ceil((datetime.fromisoformat(shipment["delivered_at"]) - window_end).total_seconds() / 3600)
    assert 48 <= hours <= 50

    for who in (buyer, seller):
        r = await client.get(f"{V1}/contracts/{cid}/compliance", headers=who.headers)
        assert r.status_code == 200, r.text
        report = r.json()
        assert (report["basis"], report["received_kg"], report["contracted_kg"]) == ("PROOF", 90, 100)
        assert (report["received_grade"], report["grade_matches"]) == ("B", False)
        assert report["temperature_status"] == "NOT_MEASURED"
        assert report["delay_hours"] == hours
        assert (report["gross"], report["penalty"]) == (8100.0, hours * 10.0)
        assert report["amount_due"] == 8100.0 - hours * 10.0
    assert (await client.get(f"{V1}/contracts/{cid}/compliance", headers=outsider.headers)).status_code == 404

    # Insert-only and private to the two parties.
    assert await _count(db_env, "SELECT count(*) FROM contract_compliance", outsider.tenant) == 0
    assert await _count(db_env, "SELECT count(*) FROM contract_compliance", buyer.tenant) == 1
    assert await _as_tenant(db_env, buyer.tenant, "UPDATE contract_compliance SET penalty = 0") == 0
    assert await _as_tenant(db_env, seller.tenant, "DELETE FROM contract_compliance") == 0

    # Payment: the seller confirms receipt, the buyer confirms sending; both settle it.
    assert (await _post(client, outsider, f"{cid}/settlement")).status_code == 404
    first = await _post(client, seller, f"{cid}/settlement")
    assert (first.status_code, first.json()["state"]) == (200, "FULFILLED")
    assert (await _post(client, seller, f"{cid}/settlement")).json()["state"] == "FULFILLED"  # a repeat changes nothing
    done = await _post(client, buyer, f"{cid}/settlement")
    assert (done.status_code, done.json()["state"]) == (200, "SETTLED")
    assert (await _post(client, buyer, f"{cid}/settlement")).json()["state"] == "SETTLED"
    assert (await _actions(client, buyer, f"contracts/{cid}"))[-3:] == ["PAYMENT_RECEIVED", "PAYMENT_SENT", "SETTLED"]
    assert await _as_tenant(db_env, buyer.tenant, "DELETE FROM contract_settlements") == 0

    # Nothing to settle before a delivery is fulfilled.
    open_contract = await _accepted(client, buyer, seller)
    assert (await _post(client, seller, f"{open_contract}/settlement")).status_code == 400


@pytest.mark.asyncio
async def test_silence_and_a_resolved_dispute_each_leave_a_report(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)

    # No proof inside the inspection window: the contracted quantity counts as received.
    quiet = await _accepted(client, buyer, seller)
    sid = await _deliver(client, seller, quiet)
    async with db_env.engine.begin() as c:
        await c.execute(
            text("SELECT set_config('app.scope','tenant',true), set_config('app.tenant_id',:t,true)"),
            {"t": str(seller.tenant)},
        )
        await c.execute(
            text("UPDATE shipments SET delivered_at = now() - interval '25 hours' WHERE id = :s"), {"s": sid}
        )
    r = await client.get(f"{V1}/contracts/{quiet}/compliance", headers=buyer.headers)
    assert r.status_code == 200, r.text
    report = r.json()
    assert (report["basis"], report["received_kg"], report["delay_hours"]) == ("SILENCE", 100, 0)
    assert (report["received_grade"], report["grade_matches"], report["amount_due"]) == (None, None, 9000.0)
    assert (await _contract_state(client, seller, quiet)) == "FULFILLED"

    # A rejected delivery has no report until the platform decides; then it reflects the proof.
    rejected = await _accepted(client, buyer, seller)
    sid = await _shipment(client, seller, rejected)
    await _ok(client, seller, sid, "assign", {"carrier": "SELLER"})
    await _ok(client, seller, sid, "pickup")
    spoiled = _proof(accepted=False, condition="Spoiled", quantity_received_kg=40, received_grade="C")
    await _ok(client, buyer, sid, "proof", spoiled)
    assert (await client.get(f"{V1}/contracts/{rejected}/compliance", headers=buyer.headers)).status_code == 404
    admin = await _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    (dispute,) = (await client.get(f"{V1}/admin/disputes", headers=admin)).json()
    assert dispute["proof"]["received_grade"] == "C"
    resolved = await client.post(
        f"{V1}/admin/disputes/{rejected}/resolve", json={"outcome": "FULFILLED", "note": "Part shipment"}, headers=admin
    )
    assert resolved.status_code == 200, resolved.text
    for who in (buyer, seller):
        report = (await client.get(f"{V1}/contracts/{rejected}/compliance", headers=who.headers)).json()
        assert (report["basis"], report["received_kg"], report["grade_matches"]) == ("PROOF", 40, False)
        assert (report["gross"], report["amount_due"]) == (3600.0, 3600.0)
