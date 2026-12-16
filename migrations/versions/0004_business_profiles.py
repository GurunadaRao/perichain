"""business profiles (tenant-private evidence) and platform audit inserts

Frozen DDL: never imports live models.

* ``business_profiles``: one per tenant. Tenant policies; platform may read and update
  (approval marks the profile VERIFIED in the same transaction as the user).
* ``audit_events_insert`` now also admits platform scope, so an admin's decision is
  appended to the applicant's own chain. Still insert-only.

Revision ID: 0004_business_profiles
Revises: 0003_onboarding
Create Date: 2026-12-06
"""

from alembic import op

revision = "0004_business_profiles"
down_revision = "0003_onboarding"
branch_labels = None
depends_on = None

_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_SCOPE = "NULLIF(current_setting('app.scope', true), '')"

TABLE = """
    CREATE TABLE business_profiles (
        id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        role VARCHAR(48) NOT NULL,
        legal_name VARCHAR(255) NOT NULL,
        gstin VARCHAR(15),
        land_identifier VARCHAR(64),
        address_line VARCHAR(500) NOT NULL,
        pin_code VARCHAR(6) NOT NULL,
        state VARCHAR(100) NOT NULL,
        country VARCHAR(2) NOT NULL,
        status VARCHAR(32) NOT NULL,
        geocode_status VARCHAR(32) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_business_profiles_tenant UNIQUE (tenant_id),
        CONSTRAINT fk_business_profiles_tenant_id FOREIGN KEY (tenant_id) REFERENCES tenants (id)
    )
"""
INDEX = "CREATE INDEX ix_business_profiles_tenant_id ON business_profiles (tenant_id)"

RLS: tuple[str, ...] = (
    "ALTER TABLE business_profiles ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE business_profiles FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY business_profiles_select ON business_profiles FOR SELECT "
    f"USING ({_SCOPE} = 'platform' OR tenant_id = {_TENANT})",
    f"CREATE POLICY business_profiles_insert ON business_profiles FOR INSERT "
    f"WITH CHECK (tenant_id = {_TENANT})",
    f"CREATE POLICY business_profiles_update ON business_profiles FOR UPDATE "
    f"USING ({_SCOPE} = 'platform' OR tenant_id = {_TENANT}) "
    f"WITH CHECK ({_SCOPE} = 'platform' OR tenant_id = {_TENANT})",
)

AUDIT_INSERT_NEW = (
    f"CREATE POLICY audit_events_insert ON audit_events FOR INSERT WITH CHECK "
    f"({_SCOPE} IN ('system', 'platform') OR tenant_id = {_TENANT})"
)
AUDIT_INSERT_OLD = (
    f"CREATE POLICY audit_events_insert ON audit_events FOR INSERT WITH CHECK "
    f"({_SCOPE} = 'system' OR tenant_id = {_TENANT})"
)


def upgrade() -> None:
    op.execute(TABLE)
    op.execute(INDEX)
    for statement in RLS:
        op.execute(statement)
    op.execute("DROP POLICY audit_events_insert ON audit_events")
    op.execute(AUDIT_INSERT_NEW)


def downgrade() -> None:
    op.execute("DROP POLICY audit_events_insert ON audit_events")
    op.execute(AUDIT_INSERT_OLD)
    op.execute("DROP TABLE IF EXISTS business_profiles")
