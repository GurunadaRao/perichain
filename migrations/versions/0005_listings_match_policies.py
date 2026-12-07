"""listings, profile coordinates, and owner-written match candidates

Frozen DDL: never imports live models.

* ``business_profiles`` gains latitude/longitude (set when a profile is geocoded).
* ``listings``: tenant-private stock; tenant-only policies (no platform, no cross-tenant).
* ``match_candidates``: unique per (tenant, profile, category). The system/platform
  insert policy is replaced: the owning tenant may write, but only VERIFIED rows backed
  by a VERIFIED business profile; platform keeps full write. UPDATE and DELETE added.
  The table is TRUNCATEd (nothing wrote to it before; DELETE would be filtered by FORCE RLS).

Revision ID: 0005_listings_match_policies
Revises: 0004_business_profiles
Create Date: 2026-12-06
"""

from alembic import op

revision = "0005_listings_match_policies"
down_revision = "0004_business_profiles"
branch_labels = None
depends_on = None

_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_SCOPE = "NULLIF(current_setting('app.scope', true), '')"
_VERIFIED_OWNER = (
    f"(tenant_id = {_TENANT} AND verification_status = 'VERIFIED' AND EXISTS ("
    f"SELECT 1 FROM business_profiles bp WHERE bp.id = match_candidates.profile_id "
    f"AND bp.tenant_id = match_candidates.tenant_id AND bp.status = 'VERIFIED'))"
)

LISTINGS = """
    CREATE TABLE listings (
        id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        profile_id UUID NOT NULL,
        product_category VARCHAR(64) NOT NULL,
        available_kg NUMERIC(14, 3) NOT NULL,
        reserved_kg NUMERIC(14, 3) NOT NULL,
        unit VARCHAR(8) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_listings_tenant_category UNIQUE (tenant_id, product_category),
        CONSTRAINT ck_listings_available_kg CHECK (available_kg >= 0),
        CONSTRAINT ck_listings_reserved_kg CHECK (reserved_kg >= 0 AND reserved_kg <= available_kg),
        CONSTRAINT fk_listings_tenant_id FOREIGN KEY (tenant_id) REFERENCES tenants (id),
        CONSTRAINT fk_listings_profile_id FOREIGN KEY (profile_id) REFERENCES business_profiles (id)
    )
"""

LISTING_RLS = (
    "ALTER TABLE listings ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE listings FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY listings_select ON listings FOR SELECT USING (tenant_id = {_TENANT})",
    f"CREATE POLICY listings_insert ON listings FOR INSERT WITH CHECK (tenant_id = {_TENANT})",
    f"CREATE POLICY listings_update ON listings FOR UPDATE USING (tenant_id = {_TENANT}) "
    f"WITH CHECK (tenant_id = {_TENANT})",
    f"CREATE POLICY listings_delete ON listings FOR DELETE USING (tenant_id = {_TENANT})",
)

NEW_POLICIES = (
    f"CREATE POLICY match_candidates_insert ON match_candidates FOR INSERT "
    f"WITH CHECK ({_SCOPE} = 'platform' OR {_VERIFIED_OWNER})",
    f"CREATE POLICY match_candidates_update ON match_candidates FOR UPDATE "
    f"USING ({_SCOPE} = 'platform' OR tenant_id = {_TENANT}) "
    f"WITH CHECK ({_SCOPE} = 'platform' OR {_VERIFIED_OWNER})",
    f"CREATE POLICY match_candidates_delete ON match_candidates FOR DELETE "
    f"USING ({_SCOPE} = 'platform' OR tenant_id = {_TENANT})",
)
OLD_INSERT = (
    f"CREATE POLICY match_candidates_insert ON match_candidates FOR INSERT "
    f"WITH CHECK ({_SCOPE} IN ('platform', 'system'))"
)


def upgrade() -> None:
    op.execute("ALTER TABLE business_profiles ADD COLUMN latitude DOUBLE PRECISION")
    op.execute("ALTER TABLE business_profiles ADD COLUMN longitude DOUBLE PRECISION")
    op.execute(LISTINGS)
    for statement in LISTING_RLS:
        op.execute(statement)
    op.execute("TRUNCATE match_candidates")
    op.execute("ALTER TABLE match_candidates DROP CONSTRAINT uq_match_candidates_profile")
    op.execute(
        "ALTER TABLE match_candidates ADD CONSTRAINT uq_match_candidates_profile_category "
        "UNIQUE (tenant_id, profile_id, product_category)"
    )
    op.execute("DROP POLICY match_candidates_insert ON match_candidates")
    for statement in NEW_POLICIES:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS match_candidates_delete ON match_candidates")
    op.execute("DROP POLICY IF EXISTS match_candidates_update ON match_candidates")
    op.execute("DROP POLICY match_candidates_insert ON match_candidates")
    op.execute(OLD_INSERT)
    op.execute("TRUNCATE match_candidates")  # rows may hold several categories per profile
    op.execute("ALTER TABLE match_candidates DROP CONSTRAINT uq_match_candidates_profile_category")
    op.execute(
        "ALTER TABLE match_candidates ADD CONSTRAINT uq_match_candidates_profile "
        "UNIQUE (tenant_id, profile_id)"
    )
    op.execute("DROP TABLE IF EXISTS listings")
    op.execute("ALTER TABLE business_profiles DROP COLUMN IF EXISTS longitude")
    op.execute("ALTER TABLE business_profiles DROP COLUMN IF EXISTS latitude")
