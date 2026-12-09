"""Phase 4 on real PostgreSQL and MinIO: shipments, carriers, delivery proof, RLS."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.helpers import ADMIN_EMAIL, ADMIN_PASSWORD, register_payload, unique_phone
from tests.integration.test_contracts_integration import (
    Actor,
    _act,
    _as_tenant,
    _count,
    _create,
    _listing,
    _shipment,
    _stock,
    _world,
)
from tests.integration.test_registration_review_integration import _login, _otp
from tests.unit.test_registration_review import DETAILS

pytestmark = pytest.mark.integration
V1 = "/api/v1"


async def _carrier(db_env: Any, email: str = "trucks@example.com") -> Actor:
    """An approved, located logistics provider."""
    client: httpx.AsyncClient = db_env.client
    phone = unique_phone()
    reg = await client.post(
        f"{V1}/auth/register",
        json=register_payload(
            email=email, tenant_name=email, phone_number=phone, role="LOGISTICS_PROVIDER"
        ),
    )
    assert reg.status_code == 201, reg.text
    headers = await _login(client, email)
    await _otp(client, headers, "EMAIL")
    await client.post(f"{V1}/onboarding/contact", json={"phone_number": phone}, headers=headers)
    await _otp(client, headers, "PHONE")
    details = {k: v for k, v in DETAILS.items() if k != "land_identifier"}
    details |= {"gstin": "37ABCDE1234F1Z5", "legal_name": "Cold Trucks Ltd"}
    sub = await client.post(f"{V1}/onboarding/designation", json=details, headers=headers)
    assert sub.status_code == 200, sub.text
    admin = await _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)  # _world already provisioned it
    for item in (await client.get(f"{V1}/admin/registrations", headers=admin)).json()["items"]:
        ok = await client.post(f"{V1}/admin/registrations/{item['application_id']}/approve", headers=admin)
        assert ok.status_code == 200, ok.text
    headers = await _login(client, email)
    profile = (await client.get(f"{V1}/registry/profile", headers=headers)).json()
    return Actor(headers, uuid.UUID(reg.json()["tenant_id"]), uuid.UUID(profile["id"]), "Cold Trucks Ltd")


async def _go(
    client: httpx.AsyncClient, who: Actor, sid: str, verb: str, body: Any = None
) -> httpx.Response:
    return await client.post(f"{V1}/shipments/{sid}/{verb}", json=body, headers=who.headers)


async def _ok(client: httpx.AsyncClient, who: Actor, sid: str, verb: str, body: Any = None) -> dict:
    r = await _go(client, who, sid, verb, body)
    assert r.status_code == 200, f"{verb}: {r.text}"
    return r.json()


async def _accepted(client: httpx.AsyncClient, buyer: Actor, seller: Actor) -> str:
    cid = (await _create(client, buyer, seller, "BUYER"))["id"]
    await _act(client, buyer, cid, "offer")
    r = await _act(client, seller, cid, "accept", listing_id=str(seller.listing))
    assert r.status_code == 200, r.text
    return cid


async def _contract_state(client: httpx.AsyncClient, who: Actor, cid: str) -> str:
    return (await client.get(f"{V1}/contracts/{cid}", headers=who.headers)).json()["state"]


async def _actions(client: httpx.AsyncClient, who: Actor, path: str) -> list[str]:
    body = (await client.get(f"{V1}/{path}/events", headers=who.headers)).json()
    assert body["chain_valid"] is True
    return [e["action"] for e in body["items"]]


def _proof(accepted: bool = True, **extra: Any) -> dict[str, Any]:
    return {"quantity_received_kg": 100, "condition": "Fresh", "accepted": accepted, **extra}


@pytest.mark.asyncio
async def test_an_outside_carrier_delivers_and_the_buyer_accepts_with_a_photo(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller", "outsider")
    buyer, seller, outsider = w["buyer"], w["seller"], w["outsider"]
    truck = await _carrier(db_env)
    await _stock(client, seller, "100")
    cid = await _accepted(client, buyer, seller)

    found = (await client.get(f"{V1}/carriers", headers=seller.headers)).json()
    assert [c["legal_name"] for c in found] == ["Cold Trucks Ltd"]

    # A carrier does not trade.
    for path in ("contracts", f"contracts/{cid}", "registry/listings"):
        r = await client.get(f"{V1}/{path}", headers=truck.headers)
        assert r.status_code == 403, f"{path}: {r.status_code}"

    sid = await _shipment(client, seller, cid)
    assert await _shipment(client, seller, cid) == sid  # one per contract
    assert (await _go(client, seller, sid, "pickup")).status_code == 400  # no carrier yet
    assert (await _go(client, buyer, sid, "assign", {"carrier": "BUYER"})).status_code == 400

    # Declined, then assigned again.
    assign = {"carrier_profile_id": found[0]["profile_id"]}
    await _ok(client, seller, sid, "assign", assign)
    assert (await _ok(client, truck, sid, "decline"))["state"] == "PLANNED"
    await _ok(client, seller, sid, "assign", assign)

    # The carrier sees what it needs and no money or contract.
    seen = await client.get(f"{V1}/shipments/{sid}", headers=truck.headers)
    assert seen.json()["my_role"] == "CARRIER" and seen.json()["contract_id"] is None
    for secret in ("price", "penalty", cid):
        assert secret not in seen.text
    assert await _count(db_env, "SELECT count(*) FROM contracts", truck.tenant) == 0

    # A stranger sees nothing.
    for path in (f"shipments/{sid}", f"shipments/{sid}/events"):
        assert (await client.get(f"{V1}/{path}", headers=outsider.headers)).status_code == 404
    assert (await _go(client, outsider, sid, "pickup")).status_code == 404
    assert (await client.get(f"{V1}/shipments", headers=outsider.headers)).json()["total"] == 0

    assert (await _go(client, truck, sid, "pickup")).status_code == 400  # the seller hands over
    for _ in range(2):  # a repeat must not move the stock twice
        await _ok(client, seller, sid, "pickup")
    mine = await _listing(client, seller)
    assert (mine["available_kg"], mine["reserved_kg"]) == ("0.000", "0.000")
    assert await _contract_state(client, buyer, cid) == "IN_TRANSIT"
    assert (await _act(client, buyer, cid, "cancel")).status_code >= 400

    await _ok(client, truck, sid, "depart")
    await _ok(client, truck, sid, "checkpoints", {"latitude": 17.0, "longitude": 80.0, "note": "Halt"})
    await _ok(client, truck, sid, "problem", {"reason": "Flat tyre"})
    assert (await _go(client, truck, sid, "arrive")).status_code == 400
    assert (await _go(client, seller, sid, "problem/clear")).status_code == 400  # not the reporter
    assert (await _ok(client, truck, sid, "problem/clear"))["state"] == "IN_TRANSIT"
    await _ok(client, truck, sid, "arrive")
    delivered = await _ok(client, truck, sid, "deliver")
    assert delivered["state"] == "DELIVERED" and delivered["delivered_at"]
    assert await _contract_state(client, buyer, cid) == "IN_TRANSIT"  # nothing fulfilled yet

    # A real upload to MinIO under the grant; the store enforces the size.
    assert (await _go(client, truck, sid, "photos", {"content_type": "image/png"})).status_code == 400
    grant = await _ok(client, buyer, sid, "photos", {"content_type": "image/png"})

    async with httpx.AsyncClient() as net:

        async def upload(data: bytes) -> httpx.Response:
            files = {"file": ("a.png", data, "image/png")}
            return await net.post(grant["upload_url"], data=grant["fields"], files=files)

        assert (await upload(b"x" * (5 * 1024 * 1024 + 1))).status_code >= 400
        sent = await upload(b"png-bytes")
        assert sent.status_code in (200, 204), sent.text

        forged = _proof(photo_keys=[grant["storage_key"] + "-missing"])
        assert (await _go(client, buyer, sid, "proof", forged)).status_code == 400
        assert (await _go(client, seller, sid, "proof", _proof())).status_code == 400

        done = await _ok(client, buyer, sid, "proof", _proof(photo_keys=[grant["storage_key"]]))
        assert done["state"] == "CLOSED"
        (url,) = done["proof"]["photo_urls"]
        assert "/pod/" in url
        await upload(b"swapped")  # reusing the grant cannot change the sealed evidence
        assert (await net.get(url)).content == b"png-bytes"

    repeat = await _ok(client, buyer, sid, "proof", _proof(accepted=False))
    assert repeat["proof"]["accepted"] is True  # written once
    assert await _contract_state(client, seller, cid) == "FULFILLED"
    assert (await _actions(client, seller, f"contracts/{cid}"))[-2:] == ["SHIPPED", "RECEIVED"]
    assert await _actions(client, truck, f"shipments/{sid}") == [
        "CREATED", "ASSIGNED", "DECLINED", "ASSIGNED", "PICKED_UP", "DEPARTED",
        "CHECKPOINT", "PROBLEM", "RESOLVED", "ARRIVED", "DELIVERED", "ACCEPTED",
    ]

    # The database holds the same lines without the API's help.
    assert await _count(db_env, "SELECT count(*) FROM shipments", outsider.tenant) == 0
    assert await _count(db_env, "SELECT count(*) FROM delivery_proofs", outsider.tenant) == 0
    assert await _count(db_env, "SELECT count(*) FROM shipments", scope="platform") == 0  # undisputed
    with pytest.raises(DBAPIError):  # the carrier is fixed after pickup
        await _as_tenant(
            db_env, seller.tenant, "UPDATE shipments SET carrier_tenant_id = :t", t=seller.tenant
        )
    assert await _as_tenant(db_env, truck.tenant, "UPDATE shipment_events SET action = 'X'") == 0
    assert await _as_tenant(db_env, buyer.tenant, "DELETE FROM delivery_proofs") == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("outcome", "final"), [("BREACHED", "CANCELLED"), ("FULFILLED", "CLOSED")])
async def test_a_rejected_delivery_goes_to_the_admin_who_closes_both(db_env, outcome, final) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)
    cid = await _accepted(client, buyer, seller)
    sid = await _shipment(client, seller, cid)
    await _ok(client, seller, sid, "assign", {"carrier": "SELLER"})
    await _ok(client, seller, sid, "pickup")

    spoiled = _proof(accepted=False, condition="Spoiled", quantity_received_kg=40)
    assert (await _ok(client, buyer, sid, "proof", spoiled))["state"] == "EXCEPTION"
    assert await _contract_state(client, seller, cid) == "DISPUTED"
    assert (await _go(client, seller, sid, "depart")).status_code == 400  # held by the dispute

    admin = await _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    (open_dispute,) = (await client.get(f"{V1}/admin/disputes", headers=admin)).json()
    assert open_dispute["proof"]["condition"] == "Spoiled"
    r = await client.post(
        f"{V1}/admin/disputes/{cid}/resolve",
        json={"outcome": outcome, "note": "Reviewed"},
        headers=admin,
    )
    assert r.status_code == 200, r.text
    view = (await client.get(f"{V1}/shipments/{sid}", headers=buyer.headers)).json()
    assert view["state"] == final
    assert await _contract_state(client, buyer, cid) == outcome
    await _actions(client, buyer, f"shipments/{sid}")  # the chain survives the platform's link


@pytest.mark.asyncio
async def test_silence_past_the_window_accepts_and_cancel_takes_the_shipment(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)

    cancelled = await _accepted(client, buyer, seller)
    planned = await _shipment(client, seller, cancelled)
    await _act(client, buyer, cancelled, "cancel")
    view = (await client.get(f"{V1}/shipments/{planned}", headers=seller.headers)).json()
    assert view["state"] == "CANCELLED"

    cid = await _accepted(client, buyer, seller)
    sid = await _shipment(client, seller, cid)
    await _ok(client, seller, sid, "assign", {"carrier": "SELLER"})
    for verb in ("pickup", "depart", "arrive", "deliver"):
        await _ok(client, seller, sid, verb)
    assert await _contract_state(client, buyer, cid) == "IN_TRANSIT"  # still inside the window
    assert (await _go(client, seller, sid, "problem", {"reason": "stall"})).status_code == 400

    async with db_env.engine.begin() as c:
        await c.execute(
            text("SELECT set_config('app.scope','tenant',true), set_config('app.tenant_id',:t,true)"),
            {"t": str(seller.tenant)},
        )
        await c.execute(
            text("UPDATE shipments SET delivered_at = now() - interval '25 hours' WHERE id = :s"),
            {"s": sid},
        )
    # Too late to dispute: the lapse is applied first.
    assert (await _act(client, buyer, cid, "dispute", reason="Late complaint")).status_code == 400
    assert await _contract_state(client, buyer, cid) == "FULFILLED"
    assert (await _go(client, buyer, sid, "proof", _proof(accepted=False))).status_code == 400
    assert (await _actions(client, seller, f"contracts/{cid}"))[-1] == "AUTO_ACCEPTED"
    assert (await _actions(client, seller, f"shipments/{sid}"))[-1] == "AUTO_ACCEPTED"


@pytest.mark.asyncio
async def test_a_suspended_carrier_leaves_the_directory(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "seller")
    truck = await _carrier(db_env)
    admin = await _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)

    async def listed() -> int:
        return len((await client.get(f"{V1}/carriers", headers=w["seller"].headers)).json())

    assert await listed() == 1
    for verb, expected in (("suspend", 0), ("reinstate", 1)):
        r = await client.post(
            f"{V1}/admin/businesses/{truck.tenant}/{verb}", json={"reason": "Review"}, headers=admin
        )
        assert r.status_code == 200, r.text
        assert await listed() == expected
