from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# All policies read transaction-local settings installed by get_db_session().
# Casting is guarded with NULLIF so an unset setting never raises a cast error.
_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_SCOPE = "NULLIF(current_setting('app.scope', true), '')"

RLS_STATEMENTS: tuple[str, ...] = (
    # Tenants: public registration may insert; admins may read across tenants.
    "ALTER TABLE tenants ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE tenants FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS tenants_select ON tenants",
    f"CREATE POLICY tenants_select ON tenants FOR SELECT USING "
    f"({_SCOPE} IN ('platform', 'system') OR id = {_TENANT})",
    "DROP POLICY IF EXISTS tenants_insert ON tenants",
    f"CREATE POLICY tenants_insert ON tenants FOR INSERT WITH CHECK ({_SCOPE} = 'system')",
    "DROP POLICY IF EXISTS tenants_update ON tenants",
    f"CREATE POLICY tenants_update ON tenants FOR UPDATE USING "
    f"({_SCOPE} = 'platform' OR id = {_TENANT}) "
    f"WITH CHECK ({_SCOPE} = 'platform' OR id = {_TENANT})",
    # Users: public login must update attempt/lock counters under system scope;
    # all other mutations stay tenant/platform scoped.
    "ALTER TABLE users ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE users FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS users_select ON users",
    f"CREATE POLICY users_select ON users FOR SELECT USING "
    f"({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT})",
    "DROP POLICY IF EXISTS users_insert ON users",
    f"CREATE POLICY users_insert ON users FOR INSERT WITH CHECK ({_SCOPE} = 'system')",
    "DROP POLICY IF EXISTS users_update ON users",
    f"CREATE POLICY users_update ON users FOR UPDATE USING "
    f"({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT}) "
    f"WITH CHECK ({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT})",
    # Audit sequence rows are lock targets. System scope represents trusted public
    # identity workflows (registration audit appends), so it may lock any tenant's
    # chain; SELECT ... FOR UPDATE also has to pass the UPDATE policy.
    "ALTER TABLE audit_sequences ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE audit_sequences FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS audit_sequences_select ON audit_sequences",
    f"CREATE POLICY audit_sequences_select ON audit_sequences FOR SELECT USING "
    f"({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT})",
    "DROP POLICY IF EXISTS audit_sequences_insert ON audit_sequences",
    f"CREATE POLICY audit_sequences_insert ON audit_sequences FOR INSERT WITH CHECK "
    f"({_SCOPE} = 'system' OR tenant_id = {_TENANT})",
    "DROP POLICY IF EXISTS audit_sequences_update ON audit_sequences",
    f"CREATE POLICY audit_sequences_update ON audit_sequences FOR UPDATE USING "
    f"({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT})",
    # Audit events are append-only: no UPDATE/DELETE policy exists by design.
    "ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE audit_events FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS audit_events_select ON audit_events",
    f"CREATE POLICY audit_events_select ON audit_events FOR SELECT USING "
    f"({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT})",
    "DROP POLICY IF EXISTS audit_events_insert ON audit_events",
    f"CREATE POLICY audit_events_insert ON audit_events FOR INSERT WITH CHECK "
    f"({_SCOPE} = 'system' OR tenant_id = {_TENANT})",
)


# Matching is the only read context that intentionally sees other tenants' rows,
# and only the public verified projection. Unverified rows stay tenant-private.
MATCHING_RLS_STATEMENTS: tuple[str, ...] = (
    "ALTER TABLE match_candidates ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE match_candidates FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS match_candidates_select ON match_candidates",
    f"CREATE POLICY match_candidates_select ON match_candidates FOR SELECT USING "
    f"({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT} "
    f"OR verification_status IN ('VERIFIED', 'KYC_VERIFIED'))",
    "DROP POLICY IF EXISTS match_candidates_insert ON match_candidates",
    f"CREATE POLICY match_candidates_insert ON match_candidates FOR INSERT WITH CHECK "
    f"({_SCOPE} IN ('platform', 'system'))",
    # No UPDATE/DELETE policy: the read model is append-only for tenant callers.
)


async def apply_rls_policies(session: AsyncSession) -> None:
    """Installs idempotent, fail-closed RLS policies on identity tables."""
    for statement in RLS_STATEMENTS:
        await session.execute(text(statement))
