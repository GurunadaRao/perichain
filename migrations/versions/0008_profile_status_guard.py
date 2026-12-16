"""only the platform may change a business profile's status

The tenant update policy covers the whole row, so without this a bug in application code
could let a business verify or un-suspend itself. Outside platform scope a profile can
only be created as DRAFT and its status can never change.

Revision ID: 0008_profile_status_guard
Revises: 0007_contract_disputes
Create Date: 2026-12-07
"""

from alembic import op

revision = "0008_profile_status_guard"
down_revision = "0007_contract_disputes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION business_profiles_status_guard() RETURNS trigger AS $$
        BEGIN
            IF current_setting('app.scope', true) IS DISTINCT FROM 'platform'
               AND NEW.status IS DISTINCT FROM (CASE WHEN TG_OP = 'INSERT' THEN 'DRAFT' ELSE OLD.status END) THEN
                RAISE EXCEPTION 'only the platform can change a profile status' USING ERRCODE = '42501';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER trg_business_profiles_status_guard BEFORE INSERT OR UPDATE ON business_profiles "
        "FOR EACH ROW EXECUTE FUNCTION business_profiles_status_guard()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_business_profiles_status_guard ON business_profiles")
    op.execute("DROP FUNCTION IF EXISTS business_profiles_status_guard()")
