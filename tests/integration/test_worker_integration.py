"""Phase 6b on real PostgreSQL: the worker's lapse jobs, the email outbox and its scope."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from perichain.infrastructure.email import EmailError
from perichain.worker import RETRY_SECONDS, Worker, worker_lock
from tests.helpers import ADMIN_EMAIL, ADMIN_PASSWORD
from tests.integration.test_contract_completion_integration import _accepted_late
from tests.integration.test_contracts_integration import (
    Actor,
    _act,
    _as_tenant,
    _create,
    _listing,
    _shipment,
    _stock,
    _terms,
    _world,
)
from tests.integration.test_registration_review_integration import _login
from tests.integration.test_registry_integration import _scalar
from tests.integration.test_shipments_integration import _accepted, _ok

pytestmark = pytest.mark.integration
V1 = "/api/v1"


class Mail:
    """Stands in for Apps Script. ``fail`` is raised for addresses containing ``only``."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.fail: Exception | None = None
        self.only = ""

    async def send(self, *, to: str, subject: str, text: str) -> None:
        if self.fail is not None and self.only in to:
            raise self.fail
        self.sent.append((to, subject, text))


def _worker(db_env: Any, mail: Mail) -> Worker:
    return Worker(sessions=db_env.session_factory, services=db_env.services, sender=mail)


async def _outbox(db_env: Any, column: str, where: str = "true") -> Any:
    return await _scalar(db_env, f"SELECT {column} FROM email_outbox WHERE {where}", scope="worker")


async def _as_worker(db_env: Any, sql: str) -> int:
    async with db_env.engine.begin() as c:
        await c.execute(text("SELECT set_config('app.scope','worker',true)"))
        return int((await c.execute(text(sql))).rowcount)


async def _offer(client: httpx.AsyncClient, buyer: Actor, seller: Actor) -> str:
    cid = (await _create(client, buyer, seller, "BUYER"))["id"]
    assert (await _act(client, buyer, cid, "offer")).status_code == 200
    return cid


@pytest.mark.asyncio
async def test_lapses_run_with_nobody_looking_and_name_the_silent_party(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)

    delivered = await _accepted(client, buyer, seller)
    sid = await _shipment(client, seller, delivered)
    await _ok(client, seller, sid, "assign", {"carrier": "SELLER"})
    for verb in ("pickup", "depart", "arrive", "deliver"):
        await _ok(client, seller, sid, verb)
    held = await _accepted_late(client, buyer, seller)  # its delivery window has closed
    await _as_tenant(
        db_env, seller.tenant,
        "UPDATE shipments SET delivered_at = now() - interval '25 hours' WHERE id = :s", s=uuid.UUID(sid),
    )

    mail = Mail()
    counts = await _worker(db_env, mail).tick()
    assert (counts["accepted"], counts["released"], counts["errors"]) == (1, 1, 0), counts

    async def event(cid: str, action: str, column: str) -> Any:
        return await _scalar(
            db_env,
            f"SELECT {column} FROM contract_events WHERE contract_id = :c AND action = :a",
            scope="tenant", tenant=buyer.tenant, c=uuid.UUID(cid), a=action,
        )

    assert await event(delivered, "AUTO_ACCEPTED", "actor_tenant_id") == buyer.tenant
    assert await event(delivered, "AUTO_ACCEPTED", "payload->>'source'") == "WORKER"
    assert await event(held, "EXPIRED", "actor_tenant_id") == seller.tenant
    assert await event(held, "EXPIRED", "payload->>'source'") == "WORKER"
    reports = await _scalar(
        db_env, "SELECT count(*) FROM contract_compliance", scope="tenant", tenant=buyer.tenant
    )
    assert reports == 1
    assert (await _listing(client, seller))["reserved_kg"] == "0.000"

    # Nothing is left to do, and the chains still verify.
    again = await _worker(db_env, mail).tick()
    assert (again["accepted"], again["released"], again["queued"], again["errors"]) == (0, 0, 0, 0), again
    for cid in (delivered, held):
        body = (await client.get(f"{V1}/contracts/{cid}/events", headers=buyer.headers)).json()
        assert body["chain_valid"] is True


@pytest.mark.asyncio
async def test_only_what_waits_on_the_other_party_is_emailed_once(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)
    cid = await _offer(client, buyer, seller)

    mail = Mail()
    worker = _worker(db_env, mail)
    first = await worker.tick()
    assert (first["queued"], first["sent"], first["errors"]) == (1, 1, 0), first
    to, subject, body = mail.sent[0]
    assert to == "seller@example.com" and subject == "PeriChain: Buyer Ltd sent an offer"
    assert body.endswith("Open PeriChain to respond.")
    again = await worker.tick()  # the rescan overlaps; the unique key holds
    assert (again["queued"], again["sent"]) == (0, 0)

    # The buyer turns email off; the in-app centre still has the counter.
    assert (await client.get(f"{V1}/notifications/preferences", headers=buyer.headers)).json() == {"email": True}
    off = await client.put(f"{V1}/notifications/preferences", json={"email": False}, headers=buyer.headers)
    assert off.status_code == 200, off.text
    counter = await client.post(
        f"{V1}/contracts/{cid}/counter",
        json={"terms": _terms(80), "listing_id": str(seller.listing), "reason": "Only 80 spare"},
        headers=seller.headers,
    )
    assert counter.status_code == 200, counter.text
    assert (await worker.tick())["queued"] == 0
    assert (await client.get(f"{V1}/notifications/unread-count", headers=buyer.headers)).json()["unread"] == 1

    # An acceptance is in-app only.
    assert (await _act(client, buyer, cid, "accept")).status_code == 200
    assert (await worker.tick())["queued"] == 0
    assert len(mail.sent) == 1


@pytest.mark.asyncio
async def test_a_failing_send_backs_off_dies_and_can_be_requeued(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller", "other")
    buyer, seller, other = w["buyer"], w["seller"], w["other"]
    await _stock(client, seller)
    await _stock(client, other)
    await _offer(client, buyer, seller)
    await _offer(client, buyer, other)

    mail = Mail()
    mail.fail, mail.only = RuntimeError("secret-url"), "seller@"
    worker = _worker(db_env, mail)
    settings = db_env.services.settings

    settings.EMAIL_DAILY_LIMIT = 0  # over the cap: rows wait, nothing fails
    capped = await worker.tick()
    assert (capped["queued"], capped["sent"], capped["failed"]) == (2, 0, 0), capped
    settings.EMAIL_DAILY_LIMIT = 80

    # One bad row does not stop the other.
    counts = await worker.tick()
    assert (counts["sent"], counts["failed"]) == (1, 1), counts
    mine = f"recipient_tenant_id = '{seller.tenant}'"
    assert await _outbox(db_env, "last_error", mine) == "RuntimeError"  # never the message
    wait = await _outbox(db_env, "EXTRACT(EPOCH FROM next_attempt_at - now())", mine)
    assert 0 < float(wait) <= RETRY_SECONDS[0]
    assert (await worker.tick())["failed"] == 0  # not due yet

    mail.fail = EmailError("Rejected")
    for _ in RETRY_SECONDS:
        await _as_worker(db_env, "UPDATE email_outbox SET next_attempt_at = now() WHERE status = 'PENDING'")
        assert (await worker.tick())["failed"] == 1
    assert await _outbox(db_env, "status", mine) == "DEAD"
    assert await _outbox(db_env, "attempts", mine) == len(RETRY_SECONDS) + 1

    admin = await _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    dead = (await client.get(f"{V1}/admin/notifications/dead", headers=admin)).json()
    assert [(d["business_name"], d["last_error"]) for d in dead] == [("Seller Ltd", "Rejected")]
    assert "seller@example.com" not in str(dead)
    status = (await client.get(f"{V1}/admin/worker", headers=admin)).json()
    assert status["outbox"] == {"DEAD": 1, "SENT": 1} and status["heartbeat_age_seconds"] < 60

    url = f"{V1}/admin/notifications/dead/{dead[0]['id']}/requeue"
    assert (await client.post(url, headers=admin)).status_code == 204
    assert (await client.post(url, headers=admin)).status_code == 404  # no longer dead
    mail.fail = None
    assert (await worker.tick())["sent"] == 1


@pytest.mark.asyncio
async def test_the_worker_scope_reads_little_writes_nothing_else_and_runs_alone(db_env) -> None:
    client: httpx.AsyncClient = db_env.client
    w = await _world(db_env, "buyer", "seller")
    buyer, seller = w["buyer"], w["seller"]
    await _stock(client, seller)
    await _create(client, buyer, seller, "BUYER")  # a draft: private to its author
    await _offer(client, buyer, seller)
    await _worker(db_env, Mail()).tick()

    # It sees the offer, not the draft, and cannot touch it.
    assert await _scalar(db_env, "SELECT count(*) FROM contracts", scope="worker") == 1
    assert await _as_worker(db_env, "UPDATE contracts SET state = 'CANCELLED'") == 0
    assert await _scalar(db_env, "SELECT count(*) FROM business_profiles", scope="worker") == 0

    # A tenant sees neither of the worker's tables.
    for table in ("email_outbox", "worker_state"):
        count = await _scalar(db_env, f"SELECT count(*) FROM {table}", scope="tenant", tenant=seller.tenant)
        assert count == 0, table

    async with worker_lock(db_env.engine) as first:
        async with worker_lock(db_env.engine) as second:
            assert (first, second) == (True, False)
    async with worker_lock(db_env.engine) as after:
        assert after is True
