from __future__ import annotations

import re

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
    # Platform scope may append too: an admin's approval is recorded in the applicant's
    # own chain. Still insert-only; there is no UPDATE or DELETE policy.
    f"CREATE POLICY audit_events_insert ON audit_events FOR INSERT WITH CHECK "
    f"({_SCOPE} IN ('system', 'platform') OR tenant_id = {_TENANT})",
)


# Matching is the only read context that intentionally sees other tenants' rows,
# and only the public verified projection. Unverified rows stay tenant-private.
_VERIFIED_OWNER = (
    f"(tenant_id = {_TENANT} AND verification_status = 'VERIFIED' AND EXISTS ("
    f"SELECT 1 FROM business_profiles bp WHERE bp.id = match_candidates.profile_id "
    f"AND bp.tenant_id = match_candidates.tenant_id AND bp.status = 'VERIFIED'))"
)
MATCHING_RLS_STATEMENTS: tuple[str, ...] = (
    "ALTER TABLE match_candidates ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE match_candidates FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS match_candidates_select ON match_candidates",
    f"CREATE POLICY match_candidates_select ON match_candidates FOR SELECT USING "
    f"({_SCOPE} IN ('platform', 'system') OR tenant_id = {_TENANT} "
    f"OR verification_status IN ('VERIFIED', 'KYC_VERIFIED'))",
    "DROP POLICY IF EXISTS match_candidates_insert ON match_candidates",
    f"CREATE POLICY match_candidates_insert ON match_candidates FOR INSERT WITH CHECK "
    f"({_SCOPE} = 'platform' OR {_VERIFIED_OWNER})",
    "DROP POLICY IF EXISTS match_candidates_update ON match_candidates",
    f"CREATE POLICY match_candidates_update ON match_candidates FOR UPDATE "
    f"USING ({_SCOPE} = 'platform' OR tenant_id = {_TENANT}) "
    f"WITH CHECK ({_SCOPE} = 'platform' OR {_VERIFIED_OWNER})",
    "DROP POLICY IF EXISTS match_candidates_delete ON match_candidates",
    f"CREATE POLICY match_candidates_delete ON match_candidates FOR DELETE "
    f"USING ({_SCOPE} = 'platform' OR tenant_id = {_TENANT})",
)

LISTINGS_RLS_STATEMENTS: tuple[str, ...] = (
    "ALTER TABLE listings ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE listings FORCE ROW LEVEL SECURITY",
    *(
        stmt
        for command, clause in (
            ("SELECT", f"USING (tenant_id = {_TENANT})"),
            ("INSERT", f"WITH CHECK (tenant_id = {_TENANT})"),
            ("UPDATE", f"USING (tenant_id = {_TENANT}) WITH CHECK (tenant_id = {_TENANT})"),
            ("DELETE", f"USING (tenant_id = {_TENANT})"),
        )
        for stmt in (
            f"DROP POLICY IF EXISTS listings_{command.lower()} ON listings",
            f"CREATE POLICY listings_{command.lower()} ON listings FOR {command} {clause}",
        )
    ),
)


# Onboarding applications are tenant-private. Registration inserts them under system
# scope; the registrant (tenant scope) advances them; platform admins review them.
ONBOARDING_RLS_STATEMENTS: tuple[str, ...] = (
    "ALTER TABLE registration_applications ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE registration_applications FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS registration_applications_select ON registration_applications",
    f"CREATE POLICY registration_applications_select ON registration_applications FOR SELECT "
    f"USING ({_SCOPE} = 'platform' OR tenant_id = {_TENANT})",
    "DROP POLICY IF EXISTS registration_applications_insert ON registration_applications",
    f"CREATE POLICY registration_applications_insert ON registration_applications FOR INSERT "
    f"WITH CHECK ({_SCOPE} = 'system')",
    "DROP POLICY IF EXISTS registration_applications_update ON registration_applications",
    f"CREATE POLICY registration_applications_update ON registration_applications FOR UPDATE "
    f"USING ({_SCOPE} = 'platform' OR tenant_id = {_TENANT}) "
    f"WITH CHECK ({_SCOPE} = 'platform' OR tenant_id = {_TENANT})",
)


BUSINESS_RLS_STATEMENTS: tuple[str, ...] = (
    "ALTER TABLE business_profiles ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE business_profiles FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS business_profiles_select ON business_profiles",
    f"CREATE POLICY business_profiles_select ON business_profiles FOR SELECT "
    f"USING ({_SCOPE} = 'platform' OR tenant_id = {_TENANT})",
    "DROP POLICY IF EXISTS business_profiles_insert ON business_profiles",
    f"CREATE POLICY business_profiles_insert ON business_profiles FOR INSERT "
    f"WITH CHECK (tenant_id = {_TENANT})",
    "DROP POLICY IF EXISTS business_profiles_update ON business_profiles",
    f"CREATE POLICY business_profiles_update ON business_profiles FOR UPDATE "
    f"USING ({_SCOPE} = 'platform' OR tenant_id = {_TENANT}) "
    f"WITH CHECK ({_SCOPE} = 'platform' OR tenant_id = {_TENANT})",
)


def participant_policy_statements(table: str, *, name: str | None = None) -> tuple[str, ...]:
    """SELECT/UPDATE policies for a table shared by two tenants (buyer and seller).

    A row is visible to, and updatable by, either party. ``WITH CHECK`` repeats the
    predicate so a write cannot hand the row to a pair that excludes the writer.
    Migrations inline the resulting SQL (they never call this at upgrade time).
    """
    base = name or table
    party = f"(buyer_tenant_id = {_TENANT} OR seller_tenant_id = {_TENANT})"
    return (
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY {base}_participant_select ON {table} FOR SELECT USING ({party})",
        f"CREATE POLICY {base}_participant_update ON {table} FOR UPDATE "
        f"USING ({party}) WITH CHECK ({party})",
    )


_PARTY = f"(buyer_tenant_id = {_TENANT} OR seller_tenant_id = {_TENANT})"
_VERIFIED_PROFILE = (
    f"EXISTS (SELECT 1 FROM business_profiles bp WHERE bp.tenant_id = {_TENANT} AND bp.status = 'VERIFIED')"
)

# Mirrors migration 0006. Versions, events and reservations carry the parent's party columns
# (composite foreign key), so the same party predicate guards all four tables.
_CONTRACTS_RLS_RAW: tuple[str, ...] = (
    *participant_policy_statements("contracts"),
    f"CREATE POLICY contracts_insert ON contracts FOR INSERT WITH CHECK "
    f"(creator_tenant_id = {_TENANT} AND {_PARTY} AND {_VERIFIED_PROFILE})",
    "ALTER TABLE contract_versions ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE contract_versions FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY contract_versions_participant_select ON contract_versions FOR SELECT USING {_PARTY}",
    f"CREATE POLICY contract_versions_insert ON contract_versions FOR INSERT WITH CHECK {_PARTY}",
    "ALTER TABLE contract_events ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE contract_events FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY contract_events_participant_select ON contract_events FOR SELECT USING {_PARTY}",
    f"CREATE POLICY contract_events_insert ON contract_events FOR INSERT "
    f"WITH CHECK (actor_tenant_id = {_TENANT} AND {_PARTY})",
    "ALTER TABLE reservations ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE reservations FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY reservations_participant_select ON reservations FOR SELECT USING {_PARTY}",
    f"CREATE POLICY reservations_insert ON reservations FOR INSERT WITH CHECK (seller_tenant_id = {_TENANT})",
    f"CREATE POLICY reservations_seller_update ON reservations FOR UPDATE "
    f"USING (seller_tenant_id = {_TENANT}) WITH CHECK (seller_tenant_id = {_TENANT})",
    f"CREATE POLICY reservations_buyer_release ON reservations FOR UPDATE "
    f"USING (buyer_tenant_id = {_TENANT}) WITH CHECK (buyer_tenant_id = {_TENANT} AND status = 'RELEASED')",
)


def _idempotent(statements: tuple[str, ...]) -> tuple[str, ...]:
    """Puts ``DROP POLICY IF EXISTS`` before every ``CREATE POLICY`` so re-applying is safe."""
    out: list[str] = []
    for statement in statements:
        match = re.match(r"CREATE POLICY (\w+) ON (\w+)", statement)
        if match:
            out.append(f"DROP POLICY IF EXISTS {match.group(1)} ON {match.group(2)}")
        out.append(statement)
    return tuple(out)


CONTRACTS_RLS_STATEMENTS = _idempotent(_CONTRACTS_RLS_RAW)


async def apply_rls_policies(session: AsyncSession) -> None:
    """Installs idempotent, fail-closed RLS policies on every table that has them.

    Previously this looped over ``RLS_STATEMENTS`` only, so ``match_candidates`` was
    silently left without row-level security whenever this helper was the entry point.
    """
    for statement in (
        *RLS_STATEMENTS,
        *MATCHING_RLS_STATEMENTS,
        *ONBOARDING_RLS_STATEMENTS,
        *BUSINESS_RLS_STATEMENTS,
        *LISTINGS_RLS_STATEMENTS,
        *CONTRACTS_RLS_STATEMENTS,
    ):
        await session.execute(text(statement))
