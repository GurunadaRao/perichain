from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_HOLDING = "('OFFERED', 'NEGOTIATING', 'ACCEPTED')"


@dataclass(frozen=True, slots=True)
class OutboxRow:
    id: uuid.UUID
    recipient_tenant_id: uuid.UUID
    subject: str
    body: str
    attempts: int


class SQLAlchemyWorkerStore:
    """The worker's queries. Row-level security decides what each scope sees: ``worker`` for
    finding work and its own tables, ``system`` for a tenant's user, ``platform`` for the admin."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _all(self, sql: str, **params: object) -> list[Any]:
        return list(await self._session.execute(text(sql), params))

    # -- finding work (worker scope) ------------------------------------------

    async def now(self) -> datetime:
        return cast(datetime, (await self._session.execute(text("SELECT now()"))).scalar_one())

    async def due_deliveries(self, cutoff: datetime) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """(buyer, contract) for deliveries nobody answered."""
        rows = await self._all(
            "SELECT buyer_tenant_id, contract_id FROM shipments "
            "WHERE state = 'DELIVERED' AND delivered_at <= :cutoff ORDER BY contract_id",
            cutoff=cutoff,
        )
        return [(r[0], r[1]) for r in rows]

    async def lapsed_holds(self) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """(seller, contract) for stock held past the delivery window."""
        rows = await self._all(
            f"SELECT seller_tenant_id, id FROM contracts WHERE state IN {_HOLDING} "
            "AND locked_listing_id IS NOT NULL AND (terms->>'window_end')::timestamptz < now() "
            "ORDER BY id"
        )
        return [(r[0], r[1]) for r in rows]

    async def tenants_with_events(self, since: datetime) -> list[uuid.UUID]:
        rows = await self._all(
            """
            SELECT buyer_tenant_id FROM contract_events WHERE occurred_at > :since
            UNION SELECT seller_tenant_id FROM contract_events WHERE occurred_at > :since
            UNION SELECT unnest(ARRAY[s.buyer_tenant_id, s.seller_tenant_id, s.carrier_tenant_id])
                  FROM shipment_events e JOIN shipments s ON s.id = e.shipment_id
                  WHERE e.occurred_at > :since
            """,
            since=since,
        )
        return [r[0] for r in rows if r[0] is not None]

    # -- a tenant's one user (system scope) -----------------------------------

    async def owner(self, tenant_id: uuid.UUID) -> tuple[uuid.UUID, str] | None:
        rows = await self._all(
            "SELECT id, email FROM users WHERE tenant_id = :t ORDER BY created_at LIMIT 1", t=tenant_id
        )
        return (rows[0][0], rows[0][1]) if rows else None

    # -- outbox and state (worker scope) --------------------------------------

    async def state(self, name: str) -> datetime | None:
        rows = await self._all("SELECT value FROM worker_state WHERE name = :n", n=name)
        return rows[0][0] if rows else None

    async def set_state(self, name: str, value: datetime, info: Mapping[str, int] | None = None) -> None:
        await self._session.execute(
            text(
                "INSERT INTO worker_state (name, value, info) VALUES (:n, :v, CAST(:i AS jsonb)) "
                "ON CONFLICT (name) DO UPDATE SET value = excluded.value, info = excluded.info"
            ),
            {"n": name, "v": value, "i": json.dumps(dict(info or {}))},
        )

    async def enqueue(self, *, event_id: uuid.UUID, recipient: uuid.UUID, subject: str, body: str) -> bool:
        """False when this event is already queued for this recipient."""
        result = await self._session.execute(
            text(
                "INSERT INTO email_outbox (id, event_id, recipient_tenant_id, subject, body) "
                "VALUES (:id, :e, :r, :s, :b) ON CONFLICT (event_id, recipient_tenant_id) DO NOTHING "
                "RETURNING id"
            ),
            {"id": uuid.uuid4(), "e": event_id, "r": recipient, "s": subject[:200], "b": body[:1000]},
        )
        return result.first() is not None

    async def sent_today(self) -> int:
        rows = await self._all(
            "SELECT count(*) FROM email_outbox WHERE status = 'SENT' "
            "AND sent_at >= date_trunc('day', now(), 'UTC')"
        )
        return int(rows[0][0])

    async def due_emails(self, limit: int) -> list[OutboxRow]:
        rows = await self._all(
            "SELECT id, recipient_tenant_id, subject, body, attempts FROM email_outbox "
            "WHERE status = 'PENDING' AND next_attempt_at <= now() ORDER BY next_attempt_at, id LIMIT :l",
            l=limit,
        )
        return [OutboxRow(*r) for r in rows]

    async def mark_sent(self, row_id: uuid.UUID) -> None:
        await self._session.execute(
            text("UPDATE email_outbox SET status = 'SENT', sent_at = now(), last_error = NULL WHERE id = :id"),
            {"id": row_id},
        )

    async def mark_failed(self, row_id: uuid.UUID, *, retry_in_seconds: int | None, error: str) -> None:
        """``retry_in_seconds`` None sends the row to the dead letters."""
        await self._session.execute(
            text(
                "UPDATE email_outbox SET attempts = attempts + 1, last_error = :err, "
                "status = CASE WHEN CAST(:wait AS int) IS NULL THEN 'DEAD' ELSE 'PENDING' END, "
                "next_attempt_at = now() + make_interval(secs => COALESCE(CAST(:wait AS int), 0)) "
                "WHERE id = :id"
            ),
            {"id": row_id, "wait": retry_in_seconds, "err": error[:64]},
        )

    # -- the admin (platform scope) -------------------------------------------

    async def heartbeat(self) -> tuple[float, dict[str, int]] | None:
        """Seconds since the last tick, and what it did."""
        rows = await self._all(
            "SELECT EXTRACT(EPOCH FROM now() - value), info FROM worker_state WHERE name = 'heartbeat'"
        )
        return (float(rows[0][0]), dict(rows[0][1])) if rows else None

    async def outbox_counts(self) -> dict[str, int]:
        rows = await self._all("SELECT status, count(*) FROM email_outbox GROUP BY status")
        return {r[0]: int(r[1]) for r in rows}

    async def dead_emails(self, *, limit: int, offset: int) -> list[Mapping[str, Any]]:
        rows = await self._all(
            "SELECT o.id, o.recipient_tenant_id, bp.legal_name AS business_name, o.subject, o.attempts, "
            "o.last_error, o.created_at FROM email_outbox o "
            "LEFT JOIN business_profiles bp ON bp.tenant_id = o.recipient_tenant_id "
            "WHERE o.status = 'DEAD' ORDER BY o.created_at DESC, o.id LIMIT :l OFFSET :o",
            l=limit,
            o=offset,
        )
        return [row._mapping for row in rows]

    async def requeue(self, row_id: uuid.UUID) -> bool:
        result = await self._session.execute(
            text(
                "UPDATE email_outbox SET status = 'PENDING', attempts = 0, next_attempt_at = now(), "
                "last_error = NULL WHERE id = :id AND status = 'DEAD' RETURNING id"
            ),
            {"id": row_id},
        )
        return result.first() is not None
