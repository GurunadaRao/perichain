"""baseline identity and access schema with RLS

Revision ID: 0001_auth_schema
Revises:
Create Date: 2026-11-23
"""

from alembic import op

revision = "0001_auth_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create identity tables, system tenant and RLS policies via the shared helper."""
    from perichain.infrastructure.database.schema import create_auth_schema_sync

    create_auth_schema_sync(op.get_bind())


def downgrade() -> None:
    """Drop identity tables. RLS policies are dropped with their tables."""
    for table in ("audit_events", "audit_sequences", "users", "tenants"):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
