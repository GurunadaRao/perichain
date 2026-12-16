"""baseline identity and access schema with RLS

Frozen DDL: this revision never imports live models, so later model changes
cannot leak into it (Phase 0). Table and policy text was captured from the
models and ``rls.py`` as they stood on 2026-12-06.

Revision ID: 0001_auth_schema
Revises:
Create Date: 2026-11-23
"""

from alembic import op

revision = "0001_auth_schema"
down_revision = None
branch_labels = None
depends_on = None

SYSTEM_TENANT_ID = "00000000-0000-0000-0000-000000000000"

_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_SCOPE = "NULLIF(current_setting('app.scope', true), '')"

TABLES: tuple[str, ...] = (
    """
    CREATE TABLE tenants (
        id UUID NOT NULL,
        name VARCHAR(255) NOT NULL,
        status VARCHAR(32) NOT NULL,
        settings JSON NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id)
    )
    """,
    """
    CREATE TABLE users (
        id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        email VARCHAR(254) NOT NULL,
        hashed_password VARCHAR(255) NOT NULL,
        full_name VARCHAR(255) NOT NULL,
        phone_number VARCHAR(32) NOT NULL,
        country VARCHAR(2) NOT NULL,
        role VARCHAR(48) NOT NULL,
        status VARCHAR(32) NOT NULL,
        verification_status VARCHAR(32) NOT NULL,
        is_email_verified BOOLEAN NOT NULL,
        is_phone_verified BOOLEAN NOT NULL,
        failed_login_attempts INTEGER NOT NULL,
        locked_until TIMESTAMP WITH TIME ZONE,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_users_email_global UNIQUE (email),
        CONSTRAINT fk_users_tenant_id FOREIGN KEY (tenant_id) REFERENCES tenants (id)
    )
    """,
    "CREATE INDEX ix_users_tenant_email ON users (tenant_id, email)",
    "CREATE INDEX ix_users_tenant_id ON users (tenant_id)",
    "CREATE INDEX ix_users_tenant_status ON users (tenant_id, status)",
    """
    CREATE TABLE audit_sequences (
        tenant_id UUID NOT NULL,
        last_sequence BIGINT NOT NULL,
        last_hash VARCHAR(64) NOT NULL,
        PRIMARY KEY (tenant_id),
        CONSTRAINT fk_audit_sequences_tenant_id FOREIGN KEY (tenant_id) REFERENCES tenants (id)
    )
    """,
    """
    CREATE TABLE audit_events (
        event_id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        sequence BIGINT NOT NULL,
        actor_user_id UUID,
        action VARCHAR(64) NOT NULL,
        entity_type VARCHAR(64) NOT NULL,
        entity_id UUID,
        correlation_id VARCHAR(64) NOT NULL,
        occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
        previous_hash VARCHAR(64) NOT NULL,
        payload JSON NOT NULL,
        hash VARCHAR(64) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (event_id),
        CONSTRAINT fk_audit_events_tenant_id FOREIGN KEY (tenant_id) REFERENCES tenants (id),
        UNIQUE (hash)
    )
    """,
    "CREATE INDEX ix_audit_events_tenant_id ON audit_events (tenant_id)",
    "CREATE INDEX ix_audit_tenant_occurred ON audit_events (tenant_id, occurred_at)",
    "CREATE UNIQUE INDEX uq_audit_tenant_sequence ON audit_events (tenant_id, sequence)",
)

RLS: tuple[str, ...] = (
    # Tenants: public registration may insert; admins may read across tenants.
    "ALTER TABLE tenants ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE tenants FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY tenants_select ON tenants FOR SELECT USING "
    f"({_SCOPE} IN ('platform', 'system') OR id = {_TENANT})",
    f"CREATE POLICY tenants_insert ON tenants FOR INSERT WITH CHECK ({_SCOPE} = 'system')",
    f"CREATE POLICY tenants_update ON tenants FOR UPDATE USING "
    f"({_SCOPE} = 'platform' OR id = {_TENANT}) "
    f"WITH CHECK ({_SCOPE} = 'platform' OR id = {_TENANT})",
    # Users: public login updates attempt/lock counters under system scope.
    "ALTER TABLE users ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE users FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY users_select ON users FOR SELECT USING "
    f"({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT})",
    f"CREATE POLICY users_insert ON users FOR INSERT WITH CHECK ({_SCOPE} = 'system')",
    f"CREATE POLICY users_update ON users FOR UPDATE USING "
    f"({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT}) "
    f"WITH CHECK ({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT})",
    # Audit sequence rows are lock targets for the per-tenant hash chain.
    "ALTER TABLE audit_sequences ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE audit_sequences FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY audit_sequences_select ON audit_sequences FOR SELECT USING "
    f"({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT})",
    f"CREATE POLICY audit_sequences_insert ON audit_sequences FOR INSERT WITH CHECK "
    f"({_SCOPE} = 'system' OR tenant_id = {_TENANT})",
    f"CREATE POLICY audit_sequences_update ON audit_sequences FOR UPDATE USING "
    f"({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT})",
    # Audit events are append-only: no UPDATE/DELETE policy exists by design.
    "ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE audit_events FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY audit_events_select ON audit_events FOR SELECT USING "
    f"({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT})",
    f"CREATE POLICY audit_events_insert ON audit_events FOR INSERT WITH CHECK "
    f"({_SCOPE} = 'system' OR tenant_id = {_TENANT})",
)


def upgrade() -> None:
    """Create identity tables, the system tenant and RLS policies."""
    for statement in TABLES:
        op.execute(statement)
    op.execute(
        "INSERT INTO tenants (id, name, status, settings, created_at, updated_at) "
        f"VALUES ('{SYSTEM_TENANT_ID}', 'System', 'ACTIVE', '{{}}'::json, now(), now()) "
        "ON CONFLICT (id) DO NOTHING"
    )
    for statement in RLS:
        op.execute(statement)


def downgrade() -> None:
    """Drop this revision's tables in FK order. No CASCADE: dependents must go first."""
    for table in ("audit_events", "audit_sequences", "users", "tenants"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
