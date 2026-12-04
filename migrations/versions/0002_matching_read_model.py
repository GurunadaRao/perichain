"""add counterparty matching read model with RLS

Revision ID: 0002_matching_read_model
Revises: 0001_auth_schema
Create Date: 2026-11-23
"""

from alembic import op

revision = "0002_matching_read_model"
down_revision = "0001_auth_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the public candidate projection and its fail-closed RLS policy."""
    from perichain.infrastructure.database.schema import create_matching_schema_sync

    create_matching_schema_sync(op.get_bind())


def downgrade() -> None:
    """Drop the read model; RLS policies are dropped with the table."""
    op.execute("DROP TABLE IF EXISTS match_candidates CASCADE")
