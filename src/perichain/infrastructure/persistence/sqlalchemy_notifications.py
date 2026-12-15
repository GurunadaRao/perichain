from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.ports.notifications import (
    CARRIER_ONLY_SHIPMENT_ACTIONS,
    CONTRACT_ACTIONS,
    SHIPMENT_ACTIONS,
    FeedRow,
    INotificationRepository,
    PendingRow,
)

# Other parties' events, from the two event tables. The explicit tenant filters repeat what
# row-level security already enforces; they keep the plans on the new indexes.
_ITEMS = """
    SELECT e.id, 'CONTRACT' AS source, e.action, e.contract_id, NULL::uuid AS shipment_id,
           CASE WHEN e.actor_tenant_id = c.buyer_tenant_id THEN 'BUYER'
                WHEN e.actor_tenant_id = c.seller_tenant_id THEN 'SELLER' ELSE 'PLATFORM' END AS actor_role,
           CASE WHEN e.actor_tenant_id = c.buyer_tenant_id THEN c.buyer_name
                WHEN e.actor_tenant_id = c.seller_tenant_id THEN c.seller_name END AS actor_name,
           e.occurred_at
    FROM contract_events e JOIN contracts c ON c.id = e.contract_id
    WHERE e.actor_tenant_id <> :t
      AND (e.buyer_tenant_id = :t OR e.seller_tenant_id = :t)
      AND e.action = ANY(:contract_actions)
    UNION ALL
    SELECT e.id, 'SHIPMENT', e.action,
           CASE WHEN s.carrier_tenant_id = :t AND s.buyer_tenant_id <> :t AND s.seller_tenant_id <> :t
                THEN NULL ELSE s.contract_id END,
           s.id,
           CASE WHEN e.actor_tenant_id = s.buyer_tenant_id THEN 'BUYER'
                WHEN e.actor_tenant_id = s.seller_tenant_id THEN 'SELLER'
                WHEN e.actor_tenant_id = s.carrier_tenant_id THEN 'CARRIER' ELSE 'PLATFORM' END,
           CASE WHEN e.actor_tenant_id = s.buyer_tenant_id THEN c.buyer_name
                WHEN e.actor_tenant_id = s.seller_tenant_id THEN c.seller_name
                WHEN e.actor_tenant_id = s.carrier_tenant_id THEN s.carrier_name END,
           e.occurred_at
    FROM shipment_events e
    JOIN shipments s ON s.id = e.shipment_id
    LEFT JOIN contracts c ON c.id = s.contract_id
    WHERE e.actor_tenant_id <> :t
      AND (s.buyer_tenant_id = :t OR s.seller_tenant_id = :t OR s.carrier_tenant_id = :t)
      AND ((e.action = ANY(:shipment_actions)
            AND (e.actor_tenant_id IN (s.buyer_tenant_id, s.seller_tenant_id, s.carrier_tenant_id)
                 OR (s.carrier_tenant_id = :t AND s.buyer_tenant_id <> :t AND s.seller_tenant_id <> :t)))
           OR (e.action = ANY(:carrier_only_actions) AND s.carrier_tenant_id = :t
               AND s.buyer_tenant_id <> :t AND s.seller_tenant_id <> :t))
"""
_MARKER = (
    "COALESCE((SELECT last_read_at FROM notification_cursors WHERE tenant_id = :t), 'epoch'::timestamptz)"
)
_FEED = f"""
    WITH items AS ({_ITEMS})
    SELECT i.*, i.occurred_at > {_MARKER} AS unread
    FROM items i ORDER BY i.occurred_at DESC, i.id DESC LIMIT :limit OFFSET :offset
"""
_UNREAD = f"WITH items AS ({_ITEMS}) SELECT count(*) FROM items i WHERE i.occurred_at > {_MARKER}"
_MARK_READ = """
    INSERT INTO notification_cursors (tenant_id, last_read_at) VALUES (:t, now())
    ON CONFLICT (tenant_id) DO UPDATE SET last_read_at = excluded.last_read_at
"""

# What needs the tenant's action now. Each branch ends when the action is taken.
_PENDING = """
    SELECT CASE WHEN state = 'OFFERED' THEN 'ANSWER_OFFER' ELSE 'ANSWER_COUNTER' END AS kind,
           id AS contract_id, NULL::uuid AS shipment_id, updated_at AS since, NULL::timestamptz AS deadline
    FROM contracts
    WHERE state IN ('OFFERED', 'NEGOTIATING')
      AND ((COALESCE(proposed_by, initiated_by) = 'SELLER' AND buyer_tenant_id = :t)
        OR (COALESCE(proposed_by, initiated_by) = 'BUYER' AND seller_tenant_id = :t))
    UNION ALL
    SELECT 'APPROVE_AMENDMENT', id, NULL, updated_at, NULL
    FROM contracts
    WHERE state = 'ACCEPTED' AND pending_terms IS NOT NULL
      AND ((pending_by = 'SELLER' AND buyer_tenant_id = :t) OR (pending_by = 'BUYER' AND seller_tenant_id = :t))
    UNION ALL
    SELECT 'INSPECT_DELIVERY', contract_id, id, delivered_at, delivered_at + make_interval(secs => :window_secs)
    FROM shipments
    WHERE buyer_tenant_id = :t AND state = 'DELIVERED' AND delivered_at IS NOT NULL
    UNION ALL
    SELECT 'SHIPMENT_ASSIGNED',
           CASE WHEN seller_tenant_id <> :t AND buyer_tenant_id <> :t THEN NULL ELSE contract_id END,
           id, updated_at, NULL
    FROM shipments
    WHERE carrier_tenant_id = :t AND state = 'ASSIGNED'
    UNION ALL
    SELECT 'CONFIRM_PAYMENT', c.id, NULL, c.updated_at, NULL
    FROM contracts c
    WHERE c.state = 'FULFILLED'
      AND ((c.buyer_tenant_id = :t AND NOT EXISTS (
                SELECT 1 FROM contract_settlements x WHERE x.contract_id = c.id AND x.party = 'BUYER'))
        OR (c.seller_tenant_id = :t AND NOT EXISTS (
                SELECT 1 FROM contract_settlements x WHERE x.contract_id = c.id AND x.party = 'SELLER')))
"""


# A tenant that never opened its inbox gets a marker at the epoch: nothing counts as read.
_SET_EMAIL = """
    INSERT INTO notification_cursors (tenant_id, last_read_at, email_enabled) VALUES (:t, 'epoch', :on)
    ON CONFLICT (tenant_id) DO UPDATE SET email_enabled = excluded.email_enabled
"""
# For the worker: the same feed, with the viewer's side, since some emails go to one side only.
_SINCE = f"""
    WITH items AS ({_ITEMS})
    SELECT i.*, FALSE AS unread,
           EXISTS (SELECT 1 FROM shipments s WHERE s.id = i.shipment_id AND s.buyer_tenant_id = :t) AS viewer_is_buyer,
           EXISTS (SELECT 1 FROM shipments s WHERE s.id = i.shipment_id AND s.carrier_tenant_id = :t) AS viewer_is_carrier
    FROM items i WHERE i.occurred_at > :since ORDER BY i.occurred_at
"""


class SQLAlchemyNotificationRepository(INotificationRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _filters(tenant_id: uuid.UUID) -> dict[str, object]:
        return {
            "t": tenant_id,
            "contract_actions": list(CONTRACT_ACTIONS),
            "shipment_actions": list(SHIPMENT_ACTIONS),
            "carrier_only_actions": list(CARRIER_ONLY_SHIPMENT_ACTIONS),
        }

    async def feed(self, tenant_id: uuid.UUID, *, limit: int, offset: int) -> list[FeedRow]:
        rows = await self._session.execute(
            text(_FEED), {**self._filters(tenant_id), "limit": limit, "offset": offset}
        )
        return [FeedRow(**row._mapping) for row in rows]

    async def unread_count(self, tenant_id: uuid.UUID) -> int:
        return int((await self._session.execute(text(_UNREAD), self._filters(tenant_id))).scalar_one())

    async def mark_read(self, tenant_id: uuid.UUID) -> None:
        await self._session.execute(text(_MARK_READ), {"t": tenant_id})

    async def since(self, tenant_id: uuid.UUID, since: datetime) -> list[tuple[FeedRow, bool, bool]]:
        """Feed rows newer than ``since``, each with (viewer is buyer, viewer is carrier)."""
        rows = await self._session.execute(text(_SINCE), {**self._filters(tenant_id), "since": since})
        found = []
        for row in rows:
            fields = dict(row._mapping)
            sides = fields.pop("viewer_is_buyer"), fields.pop("viewer_is_carrier")
            found.append((FeedRow(**fields), *sides))
        return found

    async def email_enabled(self, tenant_id: uuid.UUID) -> bool:
        statement = text("SELECT email_enabled FROM notification_cursors WHERE tenant_id = :t")
        enabled = (await self._session.execute(statement, {"t": tenant_id})).scalar_one_or_none()
        return enabled is not False

    async def set_email_enabled(self, tenant_id: uuid.UUID, enabled: bool) -> None:
        await self._session.execute(text(_SET_EMAIL), {"t": tenant_id, "on": enabled})

    async def pending(self, tenant_id: uuid.UUID, *, inspection_window: timedelta) -> list[PendingRow]:
        rows = await self._session.execute(
            text(_PENDING), {"t": tenant_id, "window_secs": inspection_window.total_seconds()}
        )
        return [PendingRow(**row._mapping) for row in rows]
