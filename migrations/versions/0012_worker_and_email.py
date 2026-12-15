"""background worker: email outbox, heartbeat, opt-out and the read-only ``worker`` scope

Frozen DDL: never imports live models.

The worker finds what is due under ``app.scope = 'worker'``. That scope only reads: the two
event tables, shipments, and contracts that can still hold stock. Its only writes are to
its own two tables. Everything it changes elsewhere it changes in the affected tenant's own
scope, through the same code a request uses.

Revision ID: 0012_worker_and_email
Revises: 0011_notifications
Create Date: 2026-12-10
"""

from alembic import op

revision = "0012_worker_and_email"
down_revision = "0011_notifications"
branch_labels = None
depends_on = None

_WORKER = "current_setting('app.scope', true) = 'worker'"
_PLATFORM = "current_setting('app.scope', true) = 'platform'"

TABLES = (
    "ALTER TABLE notification_cursors ADD COLUMN email_enabled BOOLEAN NOT NULL DEFAULT TRUE",
    """
    CREATE TABLE email_outbox (
        id UUID NOT NULL,
        event_id UUID NOT NULL,
        recipient_tenant_id UUID NOT NULL,
        subject VARCHAR(200) NOT NULL,
        body VARCHAR(1000) NOT NULL,
        status VARCHAR(8) NOT NULL DEFAULT 'PENDING',
        attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        last_error VARCHAR(64),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        sent_at TIMESTAMPTZ,
        CONSTRAINT pk_email_outbox PRIMARY KEY (id),
        CONSTRAINT uq_email_outbox_event_recipient UNIQUE (event_id, recipient_tenant_id),
        CONSTRAINT fk_email_outbox_recipient FOREIGN KEY (recipient_tenant_id) REFERENCES tenants (id),
        CONSTRAINT ck_email_outbox_status CHECK (status IN ('PENDING', 'SENT', 'DEAD'))
    )
    """,
    "CREATE INDEX ix_email_outbox_due ON email_outbox (next_attempt_at) WHERE status = 'PENDING'",
    "CREATE INDEX ix_email_outbox_sent ON email_outbox (sent_at) WHERE status = 'SENT'",
    """
    CREATE TABLE worker_state (
        name VARCHAR(32) NOT NULL,
        value TIMESTAMPTZ NOT NULL,
        info JSONB NOT NULL DEFAULT '{}'::jsonb,
        CONSTRAINT pk_worker_state PRIMARY KEY (name)
    )
    """,
)

POLICIES = (
    *(
        f"ALTER TABLE {table} {mode} ROW LEVEL SECURITY"
        for table in ("email_outbox", "worker_state")
        for mode in ("ENABLE", "FORCE")
    ),
    f"CREATE POLICY email_outbox_worker_select ON email_outbox FOR SELECT USING ({_WORKER})",
    f"CREATE POLICY email_outbox_worker_insert ON email_outbox FOR INSERT WITH CHECK ({_WORKER})",
    f"CREATE POLICY email_outbox_worker_update ON email_outbox FOR UPDATE USING ({_WORKER}) WITH CHECK ({_WORKER})",
    # The admin reads the dead list and requeues.
    f"CREATE POLICY email_outbox_platform_select ON email_outbox FOR SELECT USING ({_PLATFORM})",
    f"CREATE POLICY email_outbox_platform_update ON email_outbox FOR UPDATE USING ({_PLATFORM}) WITH CHECK ({_PLATFORM})",
    f"CREATE POLICY worker_state_worker_select ON worker_state FOR SELECT USING ({_WORKER})",
    f"CREATE POLICY worker_state_worker_insert ON worker_state FOR INSERT WITH CHECK ({_WORKER})",
    f"CREATE POLICY worker_state_worker_update ON worker_state FOR UPDATE USING ({_WORKER}) WITH CHECK ({_WORKER})",
    f"CREATE POLICY worker_state_platform_select ON worker_state FOR SELECT USING ({_PLATFORM})",
    # Read-only views of what is due.
    f"CREATE POLICY contract_events_worker_select ON contract_events FOR SELECT USING ({_WORKER})",
    f"CREATE POLICY shipment_events_worker_select ON shipment_events FOR SELECT USING ({_WORKER})",
    f"CREATE POLICY shipments_worker_select ON shipments FOR SELECT USING ({_WORKER})",
    "CREATE POLICY contracts_worker_select ON contracts FOR SELECT "
    f"USING ({_WORKER} AND state IN ('OFFERED', 'NEGOTIATING', 'ACCEPTED'))",
)


def upgrade() -> None:
    for statement in (*TABLES, *POLICIES):
        op.execute(statement)


def downgrade() -> None:
    for policy, table in (
        ("contract_events_worker_select", "contract_events"),
        ("shipment_events_worker_select", "shipment_events"),
        ("shipments_worker_select", "shipments"),
        ("contracts_worker_select", "contracts"),
    ):
        op.execute(f"DROP POLICY IF EXISTS {policy} ON {table}")
    op.execute("DROP TABLE IF EXISTS worker_state")
    op.execute("DROP TABLE IF EXISTS email_outbox")
    op.execute("ALTER TABLE notification_cursors DROP COLUMN IF EXISTS email_enabled")
