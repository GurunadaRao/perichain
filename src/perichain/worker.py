"""The background worker: ``python -m perichain.cli run-worker``.

Each tick accepts lapsed deliveries, releases lapsed stock holds, queues emails for new
events and sends the due ones. It reads across tenants only in the read-only ``worker``
scope, and does the work in the affected tenant's scope through the same code a request uses.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from perichain.api.dependencies.container import get_contract_use_cases, get_shipment_service
from perichain.application.common.context import SCOPE_SYSTEM, SCOPE_TENANT, SCOPE_WORKER
from perichain.application.notifications.service import describe
from perichain.application.ports.notifications import FeedRow
from perichain.domain.shipments.shipment import Actor
from perichain.infrastructure.bootstrap import AppServices
from perichain.infrastructure.database.engine import apply_rls_context
from perichain.infrastructure.email import EmailError, IEmailSender
from perichain.infrastructure.persistence.sqlalchemy_notifications import (
    SQLAlchemyNotificationRepository,
)
from perichain.infrastructure.persistence.sqlalchemy_worker import SQLAlchemyWorkerStore

logger = structlog.get_logger(__name__)

SOURCE = "WORKER"
#: Waits after the first to fifth failure. The sixth failure is a dead letter.
RETRY_SECONDS = (60, 300, 1_800, 7_200, 43_200)
#: A transaction that commits late can carry an older time than events already scanned.
SCAN_OVERLAP = timedelta(minutes=5)
BATCH = 50
_LOCK = "perichain-worker"

# Only what leaves something waiting on the recipient, or closes a window on them.
_EMAIL_CONTRACT = {
    "OFFERED", "COUNTERED", "AMENDMENT_PROPOSED", "DISPUTED", "AUTO_ACCEPTED", "EXPIRED", "RESOLVED",
}


def wants_email(row: FeedRow, *, is_buyer: bool, is_carrier: bool) -> bool:
    if row.source == "CONTRACT":
        return row.action in _EMAIL_CONTRACT
    if row.action == "ASSIGNED":
        return is_carrier
    if row.action == "DELIVERED":
        return is_buyer
    # A carrier cannot read the contract, so it hears of a dispute from the shipment.
    return row.action == "DISPUTED" and row.contract_id is None


@asynccontextmanager
async def worker_lock(engine: AsyncEngine) -> AsyncIterator[bool]:
    """True for the one worker that may act. The lock lasts as long as its connection."""
    async with engine.connect() as connection:
        connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
        held = bool(
            (await connection.execute(text("SELECT pg_try_advisory_lock(hashtext(:k))"), {"k": _LOCK})).scalar_one()
        )
        try:
            yield held
        finally:
            if held:
                await connection.execute(text("SELECT pg_advisory_unlock(hashtext(:k))"), {"k": _LOCK})


class Worker:
    def __init__(
        self,
        *,
        sessions: async_sessionmaker[AsyncSession],
        services: AppServices,
        sender: IEmailSender,
    ) -> None:
        self._sessions = sessions
        self._services = services
        self._sender = sender
        self._window = timedelta(hours=services.settings.INSPECTION_WINDOW_HOURS)

    @asynccontextmanager
    async def _session(self, scope: str, tenant_id: uuid.UUID | None = None) -> AsyncIterator[AsyncSession]:
        async with self._sessions() as session:
            await apply_rls_context(session, tenant_id=tenant_id, scope=scope)
            yield session  # an exception skips the commit; closing rolls back
            await session.commit()

    async def _owner(self, tenant_id: uuid.UUID) -> tuple[uuid.UUID, str]:
        async with self._session(SCOPE_SYSTEM) as session:
            owner = await SQLAlchemyWorkerStore(session).owner(tenant_id)
        if owner is None:
            raise LookupError("tenant has no user")
        return owner

    async def tick(self) -> dict[str, int]:
        """One pass. A job that fails is logged; the others still run."""
        counts = {"accepted": 0, "released": 0, "queued": 0, "sent": 0, "failed": 0, "errors": 0}
        jobs: tuple[Callable[[dict[str, int]], Awaitable[None]], ...] = (
            self._accept_deliveries,
            self._release_holds,
            self._queue_emails,
            self._send_emails,
        )
        for job in jobs:
            try:
                await job(counts)
            except Exception:
                counts["errors"] += 1
                logger.exception("worker_job_failed", job=job.__name__)
        async with self._session(SCOPE_WORKER) as session:
            store = SQLAlchemyWorkerStore(session)
            await store.set_state("heartbeat", await store.now(), counts)
        logger.info("worker_tick", **counts)
        return counts

    async def _accept_deliveries(self, counts: dict[str, int]) -> None:
        async with self._session(SCOPE_WORKER) as session:
            store = SQLAlchemyWorkerStore(session)
            due = await store.due_deliveries(await store.now() - self._window)
        for buyer, contract_id in due:
            try:
                user_id, _ = await self._owner(buyer)
                async with self._session(SCOPE_TENANT, buyer) as session:
                    service = get_shipment_service(session=session, services=self._services)
                    await service.close_lapsed(Actor(buyer, user_id), contract_id=contract_id, source=SOURCE)
                counts["accepted"] += 1
            except Exception:
                counts["errors"] += 1
                logger.exception("worker_accept_failed", contract_id=str(contract_id))

    async def _release_holds(self, counts: dict[str, int]) -> None:
        async with self._session(SCOPE_WORKER) as session:
            lapsed = await SQLAlchemyWorkerStore(session).lapsed_holds()
        for seller, contract_id in lapsed:
            try:
                user_id, _ = await self._owner(seller)
                async with self._session(SCOPE_TENANT, seller) as session:
                    use_cases = get_contract_use_cases(session=session, services=self._services)
                    await use_cases.release_lapsed.execute(
                        tenant_id=seller, actor_user_id=user_id, contract_id=contract_id, source=SOURCE
                    )
                counts["released"] += 1
            except Exception:
                counts["errors"] += 1
                logger.exception("worker_release_failed", contract_id=str(contract_id))

    async def _queue_emails(self, counts: dict[str, int]) -> None:
        async with self._session(SCOPE_WORKER) as session:
            store = SQLAlchemyWorkerStore(session)
            started = await store.now()
            since = (await store.state("email_watermark") or started) - SCAN_OVERLAP
            tenants = await store.tenants_with_events(since)
        failed = False
        for tenant_id in tenants:
            try:
                # Read as the recipient, so the text holds only what it may see.
                async with self._session(SCOPE_TENANT, tenant_id) as session:
                    inbox = SQLAlchemyNotificationRepository(session)
                    if not await inbox.email_enabled(tenant_id):
                        continue
                    rows = await inbox.since(tenant_id, since)
                async with self._session(SCOPE_WORKER) as session:
                    store = SQLAlchemyWorkerStore(session)
                    for row, is_buyer, is_carrier in rows:
                        if wants_email(row, is_buyer=is_buyer, is_carrier=is_carrier):
                            counts["queued"] += await store.enqueue(
                                event_id=row.id, recipient=tenant_id, **self._compose(row)
                            )
            except Exception:
                failed = True
                counts["errors"] += 1
                logger.exception("worker_queue_failed", tenant_id=str(tenant_id))
        # ponytail: one failing tenant holds the watermark back, so scans grow until it is fixed.
        if not failed:
            async with self._session(SCOPE_WORKER) as session:
                await SQLAlchemyWorkerStore(session).set_state("email_watermark", started)

    def _compose(self, row: FeedRow) -> dict[str, str]:
        line = describe(row)
        lines = [f"{line}."]
        if row.action == "DELIVERED":
            hours = self._services.settings.INSPECTION_WINDOW_HOURS
            lines.append(f"You have {hours} hours from delivery to inspect it, or it is accepted.")
        lines.append("Open PeriChain to respond.")
        return {"subject": f"PeriChain: {line}", "body": "\n".join(lines)}

    async def _send_emails(self, counts: dict[str, int]) -> None:
        async with self._session(SCOPE_WORKER) as session:
            store = SQLAlchemyWorkerStore(session)
            room = self._services.settings.EMAIL_DAILY_LIMIT - await store.sent_today()
            due = await store.due_emails(min(room, BATCH)) if room > 0 else []
        for email in due:
            # ponytail: a crash between sending and marking sends it again (at least once).
            try:
                _, address = await self._owner(email.recipient_tenant_id)
                await self._sender.send(to=address, subject=email.subject, text=email.body)
            except Exception as exc:  # noqa: BLE001 - one bad send must not stop the rest
                wait = RETRY_SECONDS[email.attempts] if email.attempts < len(RETRY_SECONDS) else None
                async with self._session(SCOPE_WORKER) as session:
                    await SQLAlchemyWorkerStore(session).mark_failed(
                        email.id,
                        retry_in_seconds=wait,
                        # The type only: an exception's text may hold the URL or the address.
                        error=str(exc) if isinstance(exc, EmailError) else type(exc).__name__,
                    )
                logger.warning("worker_send_failed", email_id=str(email.id), error=type(exc).__name__)
                counts["failed"] += 1
                continue
            async with self._session(SCOPE_WORKER) as session:
                await SQLAlchemyWorkerStore(session).mark_sent(email.id)
            counts["sent"] += 1


async def run_forever(worker: Worker, engine: AsyncEngine, *, interval_seconds: int) -> None:
    while True:
        try:
            async with worker_lock(engine) as held:
                while held:
                    await worker.tick()
                    await asyncio.sleep(interval_seconds)
        except Exception:  # the database went away: take the lock again once it is back
            logger.exception("worker_loop_failed")
        await asyncio.sleep(interval_seconds)  # another worker holds the lock, or retry
