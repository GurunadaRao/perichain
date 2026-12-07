"""onboarding applications and unique phone numbers

Frozen DDL: never imports live models.

* Creates ``registration_applications`` (one per user) with tenant-private RLS.
* Backfills an application for every existing user from the state they already have.
* Normalises ``users.phone_number`` to E.164 with the same rules as
  ``domain.identity.value_objects.normalize_phone`` (default region IN), then adds a
  unique constraint. If two users still share a number the migration stops and lists
  them, so nobody is silently locked out or merged.

Revision ID: 0003_onboarding
Revises: 0002_matching_read_model
Create Date: 2026-12-06
"""

from alembic import op
from sqlalchemy import text

revision = "0003_onboarding"
down_revision = "0002_matching_read_model"
branch_labels = None
depends_on = None

_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_SCOPE = "NULLIF(current_setting('app.scope', true), '')"

TABLE = """
    CREATE TABLE registration_applications (
        id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        user_id UUID NOT NULL,
        step VARCHAR(32) NOT NULL,
        submission_count INTEGER NOT NULL,
        rejection_reason VARCHAR(500),
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_registration_applications_user UNIQUE (user_id),
        CONSTRAINT ck_registration_applications_submissions
            CHECK (submission_count BETWEEN 0 AND 3),
        CONSTRAINT fk_registration_applications_tenant_id FOREIGN KEY (tenant_id)
            REFERENCES tenants (id),
        CONSTRAINT fk_registration_applications_user_id FOREIGN KEY (user_id)
            REFERENCES users (id)
    )
"""
INDEX = "CREATE INDEX ix_registration_applications_tenant_id ON registration_applications (tenant_id)"

BACKFILL = """
    INSERT INTO registration_applications
        (id, tenant_id, user_id, step, submission_count, rejection_reason, created_at, updated_at)
    SELECT gen_random_uuid(), tenant_id, id,
           CASE WHEN status = 'ACTIVE' THEN 'APPROVED'
                WHEN is_phone_verified THEN 'PHONE_VERIFIED'
                WHEN is_email_verified THEN 'EMAIL_VERIFIED'
                ELSE 'STEP1_DONE' END,
           0, NULL, now(), now()
    FROM users
"""

# Mirrors normalize_phone(): strip spaces/dashes/dots/parentheses, '00' means '+', then
# +digits, 10 digits, 0+10 digits or 91+10 digits become +91XXXXXXXXXX.
NORMALISE_PHONES = r"""
    WITH cleaned AS (
        SELECT id, regexp_replace(phone_number, '[\s\-().]', '', 'g') AS raw FROM users
    ), prefixed AS (
        SELECT id, CASE WHEN raw LIKE '00%' THEN '+' || substr(raw, 3) ELSE raw END AS s
        FROM cleaned
    ), normalised AS (
        SELECT id, CASE
            WHEN s ~ '^\+[1-9][0-9]{6,14}$' THEN s
            WHEN s ~ '^[0-9]{10}$' THEN '+91' || s
            WHEN s ~ '^0[0-9]{10}$' THEN '+91' || substr(s, 2)
            WHEN s ~ '^91[0-9]{10}$' THEN '+' || s
        END AS phone
        FROM prefixed
    )
    UPDATE users u SET phone_number = n.phone
    FROM normalised n
    WHERE u.id = n.id AND n.phone IS NOT NULL AND n.phone <> u.phone_number
"""

UNREADABLE = r"SELECT id FROM users WHERE phone_number !~ '^\+[1-9][0-9]{6,14}$' ORDER BY created_at"
DUPLICATES = """
    SELECT phone_number, array_agg(id::text ORDER BY created_at)
    FROM users GROUP BY phone_number HAVING count(*) > 1 ORDER BY phone_number
"""

RLS: tuple[str, ...] = (
    "ALTER TABLE registration_applications ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE registration_applications FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY registration_applications_select ON registration_applications FOR SELECT "
    f"USING ({_SCOPE} = 'platform' OR tenant_id = {_TENANT})",
    f"CREATE POLICY registration_applications_insert ON registration_applications FOR INSERT "
    f"WITH CHECK ({_SCOPE} = 'system')",
    f"CREATE POLICY registration_applications_update ON registration_applications FOR UPDATE "
    f"USING ({_SCOPE} = 'platform' OR tenant_id = {_TENANT}) "
    f"WITH CHECK ({_SCOPE} = 'platform' OR tenant_id = {_TENANT})",
)


def _masked(phone: str) -> str:
    return "…" + phone[-4:]


def upgrade() -> None:
    bind = op.get_bind()
    # users is under FORCE RLS: read and rewrite it as the trusted system scope
    # (transaction-local, so it ends with this migration's transaction).
    op.execute("SELECT set_config('app.scope', 'system', true)")

    op.execute(TABLE)
    op.execute(INDEX)
    op.execute(BACKFILL)  # before RLS is enabled on the new table

    op.execute(NORMALISE_PHONES)
    unreadable = [str(row[0]) for row in bind.execute(text(UNREADABLE))]
    if unreadable:
        raise RuntimeError(
            "Cannot normalise the phone number of these users; fix them and re-run: "
            + ", ".join(unreadable)
        )
    duplicates = list(bind.execute(text(DUPLICATES)))
    if duplicates:
        listing = "; ".join(f"{_masked(p)} used by users {', '.join(ids)}" for p, ids in duplicates)
        raise RuntimeError(
            "Phone numbers must be unique. These users share a number after normalising; "
            "change or remove all but one, then re-run: " + listing
        )
    op.execute("ALTER TABLE users ADD CONSTRAINT uq_users_phone_number UNIQUE (phone_number)")

    for statement in RLS:
        op.execute(statement)


def downgrade() -> None:
    """Drops the constraint and the table. Phone normalisation is not reversed."""
    op.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS uq_users_phone_number")
    op.execute("DROP TABLE IF EXISTS registration_applications")
