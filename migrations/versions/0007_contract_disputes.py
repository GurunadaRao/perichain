"""platform access to disputed contracts only

``contracts.disputed_at`` is set when a party raises a dispute and never cleared. The
platform scope can read and update a contract, and read and append its events, only when
that column is set: every other contract stays private to its two parties.

Revision ID: 0007_contract_disputes
Revises: 0006_contracts
Create Date: 2026-12-07
"""

from alembic import op

revision = "0007_contract_disputes"
down_revision = "0006_contracts"
branch_labels = None
depends_on = None

_PLATFORM = "current_setting('app.scope', true) = 'platform'"
_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_DISPUTED = f"({_PLATFORM} AND disputed_at IS NOT NULL)"
_DISPUTED_PARENT = (
    f"{_PLATFORM} AND EXISTS (SELECT 1 FROM contracts c "
    "WHERE c.id = contract_events.contract_id AND c.disputed_at IS NOT NULL)"
)

_NEW_POLICIES = (
    ("contracts_platform_select", "contracts", f"FOR SELECT USING {_DISPUTED}"),
    ("contracts_platform_update", "contracts", f"FOR UPDATE USING {_DISPUTED} WITH CHECK {_DISPUTED}"),
    ("contract_events_platform_select", "contract_events", f"FOR SELECT USING ({_DISPUTED_PARENT})"),
    (
        "contract_events_platform_insert",
        "contract_events",
        f"FOR INSERT WITH CHECK (actor_tenant_id = {_TENANT} AND {_DISPUTED_PARENT})",
    ),
)


def upgrade() -> None:
    op.execute("ALTER TABLE contracts ADD COLUMN disputed_at TIMESTAMP WITH TIME ZONE")
    for name, table, body in _NEW_POLICIES:
        op.execute(f"CREATE POLICY {name} ON {table} {body}")


def downgrade() -> None:
    for name, table, _ in _NEW_POLICIES:
        op.execute(f"DROP POLICY IF EXISTS {name} ON {table}")
    op.execute("ALTER TABLE contracts DROP COLUMN IF EXISTS disputed_at")
