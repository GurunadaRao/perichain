"""Phase 3 on real PostgreSQL: two-tenant contracts, stock reservation, event chain, RLS."""

from __future__ import annotations

import asyncio
import statistics
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_registration_review_integration import _login, _scalar, _submitted
from tests.integration.test_registry_integration import ADMIN_EMAIL, ADMIN_PASSWORD, _approve_all

pytestmark = pytest.mark.integration
V1 = "/api/v1"
EVENT_KEYS = {"seq", "action", "party", "occurred_at", "version", "state"}


@dataclass
class Actor:
    headers: dict[str, str]
    tenant: uuid.UUID
    profile: uuid.UUID
    name: str
    listing: uuid.UUID | None = None


def _terms(quantity: float = 100.0) -> dict[str, Any]:
    now = datetime.now(UTC)
    return {
        "commodity_name": "Strawberries",
        "product_category": "STRAWBERRY",
        "quantity_kg": quantity,
        "quality_grade": "A",
        "price_per_kg": 90.0,
        "currency": "INR",
        "temperature_min_c": 0.0,
        "temperature_max_c": 4.0,
        "pickup_latitude": 16.54,
        "pickup_longitude": 81.52,
        "delivery_latitude": 17.38,
        "delivery_longitude": 78.48,
        "delivery_window_start": (now + timedelta(days=1)).isoformat(),
        "delivery_window_end": (now + timedelta(days=2)).isoformat(),
        "penalty_per_hour_delay": 10.0,
        "penalty_per_excursion_hour": 20.0,
    }


async def _world(db_env: Any, *labels: str) -> dict[str, Actor]:
    """Approved, logged-in businesses, one per label, each with a distinct legal name."""
    client: httpx.AsyncClient = db_env.client
    tenants: dict[str, uuid.UUID] = {}
    for label in labels:
        _, tenants[label] = await _submitted(client, f"{label}@example.com")
        async with db_env.engine.begin() as c:
            await c.execute(text("SELECT set_config('app.scope','platform',true)"))
            await c.execute(
                text("UPDATE business_profiles SET legal_name = :n WHERE tenant_id = :t"),
                {"n": f"{label.title()} Ltd", "t": tenants[label]},
            )
    await _approve_all(client, db_env)
    world: dict[str, Actor] = {}
    for label in labels:
        profile = await _scalar(
            db_env, "SELECT id FROM business_profiles WHERE tenant_id = :t", scope="platform", t=tenants[label]
        )
        headers = await _login(client, f"{label}@example.com")
        world[label] = Actor(headers, tenants[label], profile, f"{label.title()} Ltd")
    return world


async def _stock(client: httpx.AsyncClient, actor: Actor, kg: str = "500", category: str = "STRAWBERRY") -> None:
    r = await client.post(
        f"{V1}/registry/listings",
        json={"product_category": category, "available_kg": kg},
        headers=actor.headers,
    )
    assert r.status_code == 200, r.text
    actor.listing = uuid.UUID(r.json()["id"])


async def _create(
    client: httpx.AsyncClient, me: Actor, other: Actor, role: str, quantity: float = 100.0
) -> dict[str, Any]:
    r = await client.post(
        f"{V1}/contracts",
        json={"my_role": role, "counterparty_profile_id": str(other.profile), "terms": _terms(quantity)},
        headers=me.headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _act(
    client: httpx.AsyncClient, me: Actor, contract_id: str, verb: str, **body: Any
) -> httpx.Response:
    return await client.post(f"{V1}/contracts/{contract_id}/{verb}", json=body or None, headers=me.headers)


async def _listing(client: httpx.AsyncClient, actor: Actor) -> dict[str, Any]:
    r = await client.get(f"{V1}/registry/listings", headers=actor.headers)
    return next(i for i in r.json() if i["id"] == str(actor.listing))


async def _free(db_env: Any, actor: Actor) -> int:
    """What the public search row currently advertises for this seller."""
    return int(await _scalar(
        db_env, "SELECT available_kg FROM match_candidates WHERE tenant_id = :t",
        scope="tenant", tenant=actor.tenant, t=actor.tenant,
    ))


async def _count(db_env: Any, sql: str, tenant: uuid.UUID | None = None, scope: str = "tenant") -> int:
    return int(await _scalar(db_env, sql, scope=scope, tenant=tenant))


@pytest.mark.asyncio
async def test_buyer_led_contract_end_to_end_and_an_outsider_sees_nothing(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller", "outsider")
    buyer, seller, outsider = w["buyer"], w["seller"], w["outsider"]
    await _stock(client, seller)

    made = await _create(client, buyer, seller, "BUYER")
    cid = made["id"]
    assert (made["state"], made["my_role"], made["initiated_by"]) == ("DRAFT", "BUYER", "BUYER")
    assert (made["buyer_name"], made["seller_name"]) == (buyer.name, seller.name)

    # The counterparty reads the same contract; its private listing id is hidden from the buyer.
    theirs = (await client.get(f"{V1}/contracts/{cid}", headers=seller.headers)).json()
    assert theirs["my_role"] == "SELLER" and theirs["id"] == cid and theirs["terms"] == made["terms"]

    # A stranger gets 404 on every route, including events, and lists nothing.
    for method, path in (
        ("GET", ""), ("GET", "/events"), ("POST", "/offer"), ("POST", "/accept"),
        ("POST", "/reject"), ("POST", "/cancel"),
    ):
        r = await client.request(method, f"{V1}/contracts/{cid}{path}", headers=outsider.headers)
        assert r.status_code == 404, f"{method} {path}: {r.status_code}"
    assert (await client.get(f"{V1}/contracts", headers=outsider.headers)).json()["total"] == 0

    # Only the starter offers; only the other side accepts; the seller must name its listing.
    assert (await _act(client, seller, cid, "offer")).status_code == 400  # not the initiator
    assert (await _act(client, buyer, cid, "offer")).json()["state"] == "OFFERED"
    assert (await _act(client, buyer, cid, "accept")).status_code == 400  # initiator cannot accept
    assert (await _act(client, seller, cid, "accept")).status_code == 400  # no listing named
    accepted = await _act(client, seller, cid, "accept", listing_id=str(seller.listing))
    assert accepted.status_code == 200 and accepted.json()["state"] == "ACCEPTED"
    assert accepted.json()["locked_listing_id"] == str(seller.listing)
    assert (await client.get(f"{V1}/contracts/{cid}", headers=buyer.headers)).json()["locked_listing_id"] is None

    # Stock is held, and the public search row shrinks with it.
    mine = await _listing(client, seller)
    assert (mine["reserved_kg"], mine["available_kg"]) == ("100.000", "500.000")
    assert await _free(db_env, seller) == 400

    # Both parties read the same ordered, verifiable history through an allow-list.
    mine_events = await client.get(f"{V1}/contracts/{cid}/events", headers=seller.headers)
    theirs_events = await client.get(f"{V1}/contracts/{cid}/events", headers=buyer.headers)
    assert mine_events.json() == theirs_events.json()
    body = mine_events.json()
    assert body["chain_valid"] is True
    assert [(e["seq"], e["action"], e["party"], e["state"]) for e in body["items"]] == [
        (1, "CREATED", "BUYER", "DRAFT"),
        (2, "OFFERED", "BUYER", "OFFERED"),
        (3, "ACCEPTED", "SELLER", "ACCEPTED"),
    ]
    assert all(set(e) == EVENT_KEYS and e["occurred_at"] for e in body["items"])
    for secret in (str(buyer.tenant), str(seller.tenant), "actor", "correlation", "from_state"):
        assert secret not in theirs_events.text

    # Contract reads are fast with RLS on (target 100 ms; local, warm, single user).
    samples = []
    for _ in range(20):
        started = time.perf_counter()
        assert (await client.get(f"{V1}/contracts/{cid}", headers=buyer.headers)).status_code == 200
        samples.append((time.perf_counter() - started) * 1000)
    print(f"contract read median {statistics.median(samples):.1f} ms, max {max(samples):.1f} ms")
    assert statistics.median(samples) < 100


@pytest.mark.asyncio
async def test_seller_led_reserves_at_offer_and_either_exit_frees_the_stock(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)
    await _stock(client, buyer, "50", "GRAIN")  # a seller can only start a deal with a listed business

    # Offer by a seller reserves; the buyer's reject (a buyer session) releases it.
    first = (await _create(client, seller, buyer, "SELLER"))["id"]
    assert (await _act(client, seller, first, "offer")).status_code == 400  # must name a listing
    offered = await _act(client, seller, first, "offer", listing_id=str(seller.listing))
    assert offered.json()["state"] == "OFFERED"
    assert (await _listing(client, seller))["reserved_kg"] == "100.000"
    assert (await _act(client, seller, first, "reject")).status_code == 400  # initiator cannot reject
    rejected = await _act(client, buyer, first, "reject", reason="Price too high")
    assert rejected.json()["state"] == "CANCELLED"
    assert await _count(db_env, "SELECT count(*) FROM reservations WHERE status = 'ACTIVE'", seller.tenant) == 0
    assert (await _listing(client, seller))["reserved_kg"] == "0.000"  # corrected on the seller's read
    assert await _free(db_env, seller) == 500

    # Buyer accepts (no stock call), then cancels while ACCEPTED: stock comes back.
    second = (await _create(client, seller, buyer, "SELLER"))["id"]
    await _act(client, seller, second, "offer", listing_id=str(seller.listing))
    assert (await _act(client, buyer, second, "accept")).json()["state"] == "ACCEPTED"
    assert (await _listing(client, seller))["reserved_kg"] == "100.000"
    assert (await _act(client, buyer, second, "cancel")).json()["state"] == "CANCELLED"
    assert (await _listing(client, seller))["reserved_kg"] == "0.000"
    events = (await client.get(f"{V1}/contracts/{second}/events", headers=buyer.headers)).json()
    assert [e["action"] for e in events["items"]] == ["CREATED", "OFFERED", "ACCEPTED", "CANCELLED"]
    assert events["chain_valid"] is True

    # The seller's own cancel refreshes its search row immediately.
    third = (await _create(client, seller, buyer, "SELLER"))["id"]
    await _act(client, seller, third, "offer", listing_id=str(seller.listing))
    assert await _free(db_env, seller) == 400
    await _act(client, seller, third, "cancel")
    assert await _free(db_env, seller) == 500

    # A listing that is not yours is not found (and cannot be reserved).
    fourth = (await _create(client, seller, buyer, "SELLER"))["id"]
    wrong = await _act(client, seller, fourth, "offer", listing_id=str(buyer.listing))
    assert wrong.status_code == 404


@pytest.mark.asyncio
async def test_repeats_hold_stock_once_and_a_shortfall_changes_nothing(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller, "150")

    cid = (await _create(client, buyer, seller, "BUYER"))["id"]
    await _act(client, buyer, cid, "offer")
    await _act(client, buyer, cid, "offer")  # a repeat is a no-op, not an error
    for _ in range(3):
        assert (await _act(client, seller, cid, "accept", listing_id=str(seller.listing))).status_code == 200
    assert await _count(db_env, "SELECT count(*) FROM reservations", seller.tenant) == 1
    assert (await _listing(client, seller))["reserved_kg"] == "100.000"  # reserved once, not 300
    events = (await client.get(f"{V1}/contracts/{cid}/events", headers=seller.headers)).json()
    assert [e["seq"] for e in events["items"]] == [1, 2, 3] and events["chain_valid"]

    # 50 kg are free; a second contract for 100 kg must fail and leave no trace.
    # A strawberry contract cannot hold the seller's own dairy stock.
    strawberries = seller.listing
    await _stock(client, seller, "500", "DAIRY")
    mixed = (await _create(client, seller, buyer, "SELLER"))["id"]
    refused = await _act(client, seller, mixed, "offer", listing_id=str(seller.listing))
    assert refused.status_code == 400, refused.text
    assert (await _listing(client, seller))["reserved_kg"] == "0.000"
    seller.listing = strawberries

    big = (await _create(client, buyer, seller, "BUYER", quantity=100))["id"]
    await _act(client, buyer, big, "offer")
    short = await _act(client, seller, big, "accept", listing_id=str(seller.listing))
    assert short.status_code == 409 and short.json()["error"]["code"] == "INSUFFICIENT_STOCK"
    assert (await client.get(f"{V1}/contracts/{big}", headers=seller.headers)).json()["state"] == "OFFERED"
    assert await _count(db_env, "SELECT count(*) FROM reservations", seller.tenant) == 1
    assert (await _listing(client, seller))["reserved_kg"] == "100.000"
    after = (await client.get(f"{V1}/contracts/{big}/events", headers=seller.headers)).json()
    assert [e["action"] for e in after["items"]] == ["CREATED", "OFFERED"]


async def _as_tenant(db_env: Any, tenant: uuid.UUID, sql: str, **params: Any) -> int:
    """Run one statement as ``tenant`` (RLS applies); returns the affected row count."""
    async with db_env.engine.begin() as c:
        await c.execute(
            text("SELECT set_config('app.scope','tenant',true), set_config('app.tenant_id',:t,true)"),
            {"t": str(tenant)},
        )
        return int((await c.execute(text(sql), params)).rowcount)


_NEW_CONTRACT = (
    "INSERT INTO contracts (id, buyer_tenant_id, seller_tenant_id, creator_tenant_id, initiated_by, "
    "created_by_user_id, buyer_name, seller_name, state, current_version, terms, created_at, updated_at) "
    "VALUES (:id, :b, :s, :c, 'BUYER', :u, 'B', 'S', 'DRAFT', 1, CAST('{}' AS jsonb), now(), now())"
)
_NEW_EVENT = (
    "INSERT INTO contract_events (id, contract_id, seq, prev_hash, hash, actor_tenant_id, actor_user_id, "
    "action, payload, buyer_tenant_id, seller_tenant_id) VALUES (:id, :cid, :seq, :p, :h, :a, :u, 'X', "
    "CAST('{}' AS jsonb), :b, :s)"
)


@pytest.mark.asyncio
async def test_rls_and_triggers_block_party_swaps_forgeries_and_event_edits(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller", "outsider")
    buyer, seller, outsider = w["buyer"], w["seller"], w["outsider"]
    await _stock(client, seller)
    cid = (await _create(client, buyer, seller, "BUYER"))["id"]
    await _act(client, buyer, cid, "offer")
    # An applicant that is not approved (its business profile is not VERIFIED).
    _, pending = await _submitted(client, "pending@example.com")
    ids = lambda: {"id": uuid.uuid4(), "u": uuid.uuid4()}  # noqa: E731

    # A participant cannot hand the contract to a third tenant, or change the initiator.
    for column, value in (("seller_tenant_id", outsider.tenant), ("buyer_tenant_id", outsider.tenant),
                          ("creator_tenant_id", seller.tenant)):
        with pytest.raises(DBAPIError):
            await _as_tenant(db_env, buyer.tenant, f"UPDATE contracts SET {column} = :v WHERE id = :c",
                             v=value, c=cid)
    with pytest.raises(DBAPIError):
        await _as_tenant(db_env, buyer.tenant, "UPDATE contracts SET initiated_by = 'SELLER' WHERE id = :c", c=cid)
    # A stranger's UPDATE matches no row at all.
    assert await _as_tenant(db_env, outsider.tenant, "UPDATE contracts SET state = 'DRAFT'") == 0

    # Inserts: not between two other tenants, not by an unverified tenant, not as someone else.
    for tenant, b, s, c in (
        (outsider.tenant, buyer.tenant, seller.tenant, buyer.tenant),  # between two others
        (outsider.tenant, outsider.tenant, seller.tenant, buyer.tenant),  # creator is not the writer
        (pending, pending, seller.tenant, pending),  # unverified creator
    ):
        with pytest.raises(DBAPIError):
            await _as_tenant(db_env, tenant, _NEW_CONTRACT, **ids(), b=b, s=s, c=c)
    assert await _as_tenant(db_env, buyer.tenant, _NEW_CONTRACT, **ids(), b=buyer.tenant, s=seller.tenant,
                            c=buyer.tenant) == 1  # control: a legitimate insert works

    # Events and versions: no forging for a contract you are not party to, and no edits.
    event = {"cid": cid, "seq": 99, "p": "0" * 64, "h": "1" * 64, "b": buyer.tenant, "s": seller.tenant}
    with pytest.raises(DBAPIError):  # outsider is neither party, even claiming to be the actor
        await _as_tenant(db_env, outsider.tenant, _NEW_EVENT, **ids(), a=outsider.tenant, **event)
    with pytest.raises(DBAPIError):  # a party cannot write an event in another tenant's name
        await _as_tenant(db_env, buyer.tenant, _NEW_EVENT, **ids(), a=seller.tenant, **event)
    with pytest.raises(DBAPIError):  # party columns must match the contract's (composite FK)
        await _as_tenant(db_env, outsider.tenant, _NEW_EVENT, **ids(), a=outsider.tenant,
                         **{**event, "b": outsider.tenant})
    with pytest.raises(DBAPIError):  # duplicate (contract_id, seq)
        await _as_tenant(db_env, buyer.tenant, _NEW_EVENT, **ids(), a=buyer.tenant, **{**event, "seq": 1})
    for tenant in (buyer.tenant, seller.tenant):  # no UPDATE or DELETE policy: nothing matches
        assert await _as_tenant(db_env, tenant, "UPDATE contract_events SET action = 'FORGED'") == 0
        assert await _as_tenant(db_env, tenant, "DELETE FROM contract_events") == 0
        assert await _as_tenant(db_env, tenant, "UPDATE contract_versions SET change_reason = 'x'") == 0
        assert await _as_tenant(db_env, tenant, "DELETE FROM contract_versions") == 0
    assert await _count(db_env, "SELECT count(*) FROM contract_events WHERE action = 'FORGED'", scope="platform") == 0
    assert await _count(db_env, "SELECT count(*) FROM contract_events", scope="platform") == 0  # platform sees none
    assert await _count(db_env, "SELECT count(*) FROM contract_events", buyer.tenant) == 2


@pytest.mark.asyncio
async def test_a_buyer_cannot_reserve_or_touch_a_listing(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)
    cid = (await _create(client, buyer, seller, "BUYER"))["id"]
    await _act(client, buyer, cid, "offer")
    await _act(client, seller, cid, "accept", listing_id=str(seller.listing))
    reservation = await _scalar(db_env, "SELECT id FROM reservations", scope="tenant", tenant=buyer.tenant)

    # The buyer can see the reservation but cannot see or change the listing it points at.
    assert await _count(db_env, "SELECT count(*) FROM listings", buyer.tenant) == 0
    assert await _as_tenant(db_env, buyer.tenant, "UPDATE listings SET reserved_kg = 0") == 0
    with pytest.raises(DBAPIError):  # writing a reservation as the seller's counterparty
        await _as_tenant(
            db_env, buyer.tenant,
            "INSERT INTO reservations (id, contract_id, listing_id, buyer_tenant_id, seller_tenant_id, "
            "quantity_kg, status, created_at, updated_at) VALUES (:id, :c, :l, :b, :s, 1, 'ACTIVE', now(), now())",
            id=uuid.uuid4(), c=uuid.uuid4(), l=seller.listing, b=buyer.tenant, s=seller.tenant,
        )
    with pytest.raises(DBAPIError):  # the buyer can only ever release, never re-activate or resize
        await _as_tenant(db_env, buyer.tenant, "UPDATE reservations SET quantity_kg = 1 WHERE id = :r", r=reservation)
    with pytest.raises(DBAPIError):
        await _as_tenant(db_env, buyer.tenant, "UPDATE reservations SET status = 'ACTIVE' WHERE id = :r", r=reservation)
    assert await _as_tenant(db_env, buyer.tenant, "UPDATE reservations SET status = 'RELEASED' WHERE id = :r",
                            r=reservation) == 1  # releasing is allowed

    # A buyer-led contract: a "listing_id" sent by the buyer is ignored, never used to reserve.
    other = (await _create(client, buyer, seller, "BUYER"))["id"]
    await _act(client, buyer, other, "offer", listing_id=str(seller.listing))
    assert await _count(db_env, "SELECT count(*) FROM reservations", seller.tenant) == 1


@pytest.mark.asyncio
async def test_concurrent_accept_and_cancel_never_lose_an_update_or_break_the_chain(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)

    for _ in range(5):
        cid = (await _create(client, buyer, seller, "BUYER"))["id"]
        await _act(client, buyer, cid, "offer")
        accept, cancel = await asyncio.gather(
            _act(client, seller, cid, "accept", listing_id=str(seller.listing)),
            _act(client, buyer, cid, "cancel"),
        )
        assert cancel.status_code == 200 and accept.status_code in (200, 400)
        final = (await client.get(f"{V1}/contracts/{cid}", headers=buyer.headers)).json()
        assert final["state"] == "CANCELLED"  # cancel always ends it, whichever ran first
        events = (await client.get(f"{V1}/contracts/{cid}/events", headers=seller.headers)).json()
        assert [e["seq"] for e in events["items"]] == list(range(1, len(events["items"]) + 1))
        assert events["chain_valid"] is True
        assert events["items"][-1]["action"] == "CANCELLED"
        assert (await _listing(client, seller))["reserved_kg"] == "0.000"  # nothing left held


@pytest.mark.asyncio
async def test_creation_errors_listing_and_the_state_filter(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)

    def body(**changes: Any) -> dict[str, Any]:
        return {"my_role": "BUYER", "counterparty_profile_id": str(seller.profile), "terms": _terms(), **changes}

    # Not a listed business, yourself, bad window, bad temperature range, unknown field.
    unknown = await client.post(f"{V1}/contracts", json=body(counterparty_profile_id=str(uuid.uuid4())),
                                headers=buyer.headers)
    assert unknown.status_code == 404
    buyer_has_no_listing = await client.post(f"{V1}/contracts", json=body(my_role="SELLER",
                                counterparty_profile_id=str(buyer.profile)), headers=seller.headers)
    assert buyer_has_no_listing.status_code == 404  # buyers without a listing are not discoverable yet
    mine = await client.post(f"{V1}/contracts", json=body(counterparty_profile_id=str(seller.profile)),
                             headers=seller.headers)
    assert mine.status_code == 400  # seller against itself
    backwards = {**_terms(), "delivery_window_end": (datetime.now(UTC) - timedelta(days=1)).isoformat()}
    assert (await client.post(f"{V1}/contracts", json=body(terms=backwards), headers=buyer.headers)).status_code == 400
    cold = {**_terms(), "temperature_min_c": 9.0, "temperature_max_c": 4.0}
    assert (await client.post(f"{V1}/contracts", json=body(terms=cold), headers=buyer.headers)).status_code == 400
    extra = await client.post(f"{V1}/contracts", json={**body(), "buyer_tenant_id": str(buyer.tenant)},
                              headers=buyer.headers)
    assert extra.status_code == 422  # the caller cannot choose party columns
    assert await _count(db_env, "SELECT count(*) FROM contracts", scope="platform") == 0

    first = (await _create(client, buyer, seller, "BUYER"))["id"]
    second = (await _create(client, buyer, seller, "BUYER"))["id"]
    await _act(client, buyer, second, "cancel", reason="changed mind")
    everything = (await client.get(f"{V1}/contracts?limit=1", headers=buyer.headers)).json()
    assert everything["total"] == 2 and len(everything["items"]) == 1
    drafts = (await client.get(f"{V1}/contracts?state=DRAFT", headers=seller.headers)).json()
    assert [i["id"] for i in drafts["items"]] == [first] and drafts["total"] == 1
    assert (await client.get(f"{V1}/contracts?limit=0", headers=buyer.headers)).status_code == 422


@pytest.mark.asyncio
async def test_shipping_takes_the_stock_once_and_receipt_fulfils(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller", "outsider")
    buyer, seller, outsider = w["buyer"], w["seller"], w["outsider"]
    await _stock(client, seller, "100")  # the whole listing, so reserved == available

    cid = (await _create(client, buyer, seller, "BUYER"))["id"]
    await _act(client, buyer, cid, "offer")
    await _act(client, seller, cid, "accept", listing_id=str(seller.listing))
    assert (await _act(client, outsider, cid, "ship")).status_code == 404
    assert (await _act(client, buyer, cid, "ship")).status_code == 400

    for _ in range(2):  # a repeat must not take the stock twice
        shipped = await _act(client, seller, cid, "ship")
        assert shipped.status_code == 200, shipped.text
    mine = await _listing(client, seller)
    assert (mine["available_kg"], mine["reserved_kg"]) == ("0.000", "0.000")
    assert (await _act(client, buyer, cid, "cancel")).status_code >= 400

    assert (await _act(client, seller, cid, "receive")).status_code == 400
    assert (await _act(client, buyer, cid, "receive")).json()["state"] == "FULFILLED"
    events = (await client.get(f"{V1}/contracts/{cid}/events", headers=seller.headers)).json()
    assert [e["action"] for e in events["items"]][-2:] == ["SHIPPED", "RECEIVED"]
    assert events["chain_valid"] is True


@pytest.mark.asyncio
async def test_the_platform_sees_a_contract_only_once_disputed_and_settles_it(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller", "outsider")
    buyer, seller, outsider = w["buyer"], w["seller"], w["outsider"]
    await _stock(client, seller)
    admin = await _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)

    cid = (await _create(client, buyer, seller, "BUYER"))["id"]
    await _act(client, buyer, cid, "offer")
    await _act(client, seller, cid, "accept", listing_id=str(seller.listing))
    await _act(client, seller, cid, "ship")

    async def resolve(headers: dict[str, str], outcome: str = "BREACHED") -> httpx.Response:
        body = {"outcome": outcome, "note": "Photos show spoilage"}
        return await client.post(f"{V1}/admin/disputes/{cid}/resolve", json=body, headers=headers)

    # Before a dispute the platform cannot see the contract at all.
    assert await _count(db_env, "SELECT count(*) FROM contracts", scope="platform") == 0
    assert (await resolve(admin)).status_code == 404

    assert (await _act(client, outsider, cid, "dispute", reason="not mine")).status_code == 404
    assert (await _act(client, buyer, cid, "dispute")).status_code == 422  # a reason is required
    raised = await _act(client, buyer, cid, "dispute", reason="Arrived spoiled")
    assert raised.status_code == 200 and raised.json()["state"] == "DISPUTED", raised.text
    assert (await _act(client, seller, cid, "cancel")).status_code >= 400

    assert await _count(db_env, "SELECT count(*) FROM contracts", scope="platform") == 1
    assert (await client.get(f"{V1}/contracts", headers=admin)).json()["total"] == 0  # not a party
    open_disputes = (await client.get(f"{V1}/admin/disputes", headers=admin)).json()
    assert [(d["id"], d["raised_by"], d["reason"]) for d in open_disputes] == [(cid, "BUYER", "Arrived spoiled")]
    assert (await resolve(seller.headers)).status_code == 403

    done = await resolve(admin)
    assert done.status_code == 200 and done.json()["state"] == "BREACHED", done.text
    assert (await resolve(admin, "FULFILLED")).status_code >= 400  # decided once
    assert (await client.get(f"{V1}/admin/disputes", headers=admin)).json() == []
    events = (await client.get(f"{V1}/contracts/{cid}/events", headers=seller.headers)).json()
    assert [(e["action"], e["party"]) for e in events["items"]][-2:] == [
        ("DISPUTED", "BUYER"), ("RESOLVED", "PLATFORM")
    ]
    assert events["chain_valid"] is True


@pytest.mark.asyncio
async def test_a_suspended_business_takes_on_nothing_new_but_can_cancel(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)
    admin = await _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    cid = (await _create(client, buyer, seller, "BUYER"))["id"]
    await _act(client, buyer, cid, "offer")

    await client.post(
        f"{V1}/admin/businesses/{seller.tenant}/suspend", json={"reason": "Fraud report"}, headers=admin
    )
    assert (await _act(client, seller, cid, "accept", listing_id=str(seller.listing))).status_code == 400
    assert (await _act(client, seller, cid, "cancel")).json()["state"] == "CANCELLED"


@pytest.mark.asyncio
async def test_opening_listings_releases_only_holds_whose_window_has_passed(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)

    async def accepted() -> str:
        cid = (await _create(client, buyer, seller, "BUYER"))["id"]
        await _act(client, buyer, cid, "offer")
        await _act(client, seller, cid, "accept", listing_id=str(seller.listing))
        return cid

    lapsed, live, shipped = await accepted(), await accepted(), await accepted()
    await _act(client, seller, shipped, "ship")
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    async with db_env.engine.begin() as c:
        await c.execute(
            text("SELECT set_config('app.scope','tenant',true), set_config('app.tenant_id',:t,true)"),
            {"t": str(seller.tenant)},
        )
        await c.execute(
            text(
                "UPDATE contracts SET terms = terms || jsonb_build_object('window_start', CAST(:start AS text), 'window_end', CAST(:end AS text)) "
                "WHERE id IN (:a, :b)"
            ),
            {"start": (datetime.now(UTC) - timedelta(days=1)).isoformat(), "end": past, "a": lapsed, "b": shipped},
        )

    assert (await _listing(client, seller))["reserved_kg"] == "100.000"  # only the live one
    states = {
        cid: (await client.get(f"{V1}/contracts/{cid}", headers=buyer.headers)).json()["state"]
        for cid in (lapsed, live, shipped)
    }
    assert states == {lapsed: "CANCELLED", live: "ACCEPTED", shipped: "IN_TRANSIT"}
    events = (await client.get(f"{V1}/contracts/{lapsed}/events", headers=buyer.headers)).json()
    assert events["items"][-1]["action"] == "EXPIRED" and events["chain_valid"] is True
