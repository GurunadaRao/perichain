"""add counterparty matching read model with RLS

Frozen DDL: never imports live models (Phase 0).

Revision ID: 0002_matching_read_model
Revises: 0001_auth_schema
Create Date: 2026-11-23
"""

from alembic import op

revision = "0002_matching_read_model"
down_revision = "0001_auth_schema"
branch_labels = None
depends_on = None

_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_SCOPE = "NULLIF(current_setting('app.scope', true), '')"

TABLES: tuple[str, ...] = (
    """
    CREATE TABLE match_candidates (
        id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        profile_id UUID NOT NULL,
        legal_name VARCHAR(255) NOT NULL,
        country VARCHAR(2) NOT NULL,
        latitude FLOAT NOT NULL,
        longitude FLOAT NOT NULL,
        capability_vector JSON NOT NULL,
        verification_status VARCHAR(32) NOT NULL,
        product_category VARCHAR(64) NOT NULL,
        available_kg NUMERIC(14, 3) NOT NULL,
        status VARCHAR(32) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT ck_match_candidates_latitude CHECK (latitude BETWEEN -90 AND 90),
        CONSTRAINT ck_match_candidates_longitude CHECK (longitude BETWEEN -180 AND 180),
        CONSTRAINT ck_match_candidates_available_kg CHECK (available_kg >= 0),
        CONSTRAINT ck_match_candidates_country CHECK (char_length(country) = 2),
        CONSTRAINT uq_match_candidates_profile UNIQUE (tenant_id, profile_id),
        CONSTRAINT fk_match_candidates_tenant_id FOREIGN KEY (tenant_id) REFERENCES tenants (id)
    )
    """,
    "CREATE INDEX ix_match_candidates_public_search ON match_candidates "
    "(verification_status, product_category, latitude, longitude)",
    "CREATE INDEX ix_match_candidates_tenant_category ON match_candidates "
    "(tenant_id, product_category, verification_status)",
)

# Matching is the only read context that intentionally sees other tenants' rows,
# and only the public verified projection. Unverified rows stay tenant-private.
RLS: tuple[str, ...] = (
    "ALTER TABLE match_candidates ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE match_candidates FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY match_candidates_select ON match_candidates FOR SELECT USING "
    f"({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT} "
    f"OR verification_status IN ('VERIFIED', 'KYC_VERIFIED'))",
    f"CREATE POLICY match_candidates_insert ON match_candidates FOR INSERT WITH CHECK "
    f"({_SCOPE} IN ('platform', 'system'))",
    # No UPDATE/DELETE policy: the read model is append-only for tenant callers.
)


def upgrade() -> None:
    """Create the public candidate projection and its fail-closed RLS policies."""
    for statement in TABLES:
        op.execute(statement)
    for statement in RLS:
        op.execute(statement)


def downgrade() -> None:
    """Drop the read model; its policies and indexes go with the table."""
    op.execute("DROP TABLE IF EXISTS match_candidates")
