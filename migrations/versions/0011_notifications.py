"""in-app notification centre: one read marker per tenant

Frozen DDL: never imports live models.

The inbox itself is derived from ``contract_events`` and ``shipment_events``, which both
parties already read under row-level security, so no notification rows are stored. The only
new state is when a tenant last marked its inbox read. The indexes serve the feed query
(another party's events, newest first).

Revision ID: 0011_notifications
Revises: 0010_contract_completion
Create Date: 2026-12-09
"""

from alembic import op

revision = "0011_notifications"
down_revision = "0010_contract_completion"
branch_labels = None
depends_on = None

_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"

TABLES = (
    """
    CREATE TABLE notification_cursors (
        tenant_id UUID NOT NULL,
        last_read_at TIMESTAMPTZ NOT NULL,
        CONSTRAINT pk_notification_cursors PRIMARY KEY (tenant_id),
        CONSTRAINT fk_notification_cursors_tenant FOREIGN KEY (tenant_id) REFERENCES tenants (id)
    )
    """,
    "CREATE INDEX ix_contract_events_buyer_time ON contract_events (buyer_tenant_id, occurred_at DESC)",
    "CREATE INDEX ix_contract_events_seller_time ON contract_events (seller_tenant_id, occurred_at DESC)",
    "CREATE INDEX ix_shipment_events_time ON shipment_events (occurred_at DESC)",
)

POLICIES = (
    "ALTER TABLE notification_cursors ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE notification_cursors FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY notification_cursors_own_select ON notification_cursors FOR SELECT USING (tenant_id = {_TENANT})",
    f"CREATE POLICY notification_cursors_own_insert ON notification_cursors FOR INSERT WITH CHECK (tenant_id = {_TENANT})",
    f"CREATE POLICY notification_cursors_own_update ON notification_cursors FOR UPDATE "
    f"USING (tenant_id = {_TENANT}) WITH CHECK (tenant_id = {_TENANT})",
)


def upgrade() -> None:
    for statement in (*TABLES, *POLICIES):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_shipment_events_time")
    op.execute("DROP INDEX IF EXISTS ix_contract_events_seller_time")
    op.execute("DROP INDEX IF EXISTS ix_contract_events_buyer_time")
    op.execute("DROP TABLE IF EXISTS notification_cursors")
