"""Phase 0 gate: every table is row-level-secured, and the policy set is exactly known.

Runs against a database built by ``alembic upgrade head`` (see ``db_env``), so it
checks the real migrated schema, not ``create_all`` output. Any new table or policy
must be added to ``EXPECTED_POLICIES`` (or ``RLS_EXEMPT``) deliberately; forgetting
fails the build. Later phases extend the expected set as they add tables.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

pytestmark = pytest.mark.integration

# Tables that are intentionally outside RLS (migration bookkeeping only).
RLS_EXEMPT = {"alembic_version"}

# table -> {policy name: command}. Exact: an unlisted policy fails the test.
EXPECTED_POLICIES: dict[str, dict[str, str]] = {
    "tenants": {
        "tenants_select": "SELECT",
        "tenants_insert": "INSERT",
        "tenants_update": "UPDATE",
    },
    "users": {
        "users_select": "SELECT",
        "users_insert": "INSERT",
        "users_update": "UPDATE",
    },
    "audit_sequences": {
        "audit_sequences_select": "SELECT",
        "audit_sequences_insert": "INSERT",
        "audit_sequences_update": "UPDATE",
    },
    # Append-only: no UPDATE or DELETE policy may ever appear here.
    "audit_events": {
        "audit_events_select": "SELECT",
        "audit_events_insert": "INSERT",
    },
    "match_candidates": {
        "match_candidates_select": "SELECT",
        "match_candidates_insert": "INSERT",
        "match_candidates_update": "UPDATE",
        "match_candidates_delete": "DELETE",
    },
    "listings": {
        "listings_select": "SELECT",
        "listings_insert": "INSERT",
        "listings_update": "UPDATE",
        "listings_delete": "DELETE",
    },
    "business_profiles": {
        "business_profiles_select": "SELECT",
        "business_profiles_insert": "INSERT",
        "business_profiles_update": "UPDATE",
    },
    # Shared by two tenants: visible to either party. Versions and events are insert-only
    # (no UPDATE or DELETE policy may ever appear); a buyer may only release a reservation.
    "contracts": {
        "contracts_worker_select": "SELECT",
        "contracts_participant_select": "SELECT",
        "contracts_participant_update": "UPDATE",
        "contracts_insert": "INSERT",
        "contracts_platform_select": "SELECT",
        "contracts_platform_update": "UPDATE",
    },
    "contract_versions": {
        "contract_versions_participant_select": "SELECT",
        "contract_versions_insert": "INSERT",
    },
    "contract_events": {
        "contract_events_worker_select": "SELECT",
        "contract_events_participant_select": "SELECT",
        "contract_events_insert": "INSERT",
        "contract_events_platform_select": "SELECT",
        "contract_events_platform_insert": "INSERT",
    },
    "reservations": {
        "reservations_participant_select": "SELECT",
        "reservations_insert": "INSERT",
        "reservations_seller_update": "UPDATE",
        "reservations_buyer_release": "UPDATE",
    },
    # Shared by buyer, seller and carrier. Events and proofs are insert-only.
    "shipments": {
        "shipments_worker_select": "SELECT",
        "shipments_member_select": "SELECT",
        "shipments_member_update": "UPDATE",
        "shipments_seller_insert": "INSERT",
        "shipments_platform_select": "SELECT",
        "shipments_platform_update": "UPDATE",
    },
    "shipment_events": {
        "shipment_events_worker_select": "SELECT",
        "shipment_events_member_select": "SELECT",
        "shipment_events_insert": "INSERT",
        "shipment_events_platform_select": "SELECT",
        "shipment_events_platform_insert": "INSERT",
    },
    "delivery_proofs": {
        "delivery_proofs_member_select": "SELECT",
        "delivery_proofs_buyer_insert": "INSERT",
        "delivery_proofs_platform_select": "SELECT",
    },
    # Insert-only, shared by the two parties; the platform reads and writes a compliance
    # row only for a disputed contract.
    "contract_compliance": {
        "contract_compliance_party_select": "SELECT",
        "contract_compliance_party_insert": "INSERT",
        "contract_compliance_platform_select": "SELECT",
        "contract_compliance_platform_insert": "INSERT",
    },
    "contract_settlements": {
        "contract_settlements_party_select": "SELECT",
        "contract_settlements_own_insert": "INSERT",
    },
    # One read marker per tenant, visible to that tenant only.
    "notification_cursors": {
        "notification_cursors_own_select": "SELECT",
        "notification_cursors_own_insert": "INSERT",
        "notification_cursors_own_update": "UPDATE",
    },
    # The worker's own tables; the admin reads them and requeues dead email.
    "email_outbox": {
        "email_outbox_worker_select": "SELECT",
        "email_outbox_worker_insert": "INSERT",
        "email_outbox_worker_update": "UPDATE",
        "email_outbox_platform_select": "SELECT",
        "email_outbox_platform_update": "UPDATE",
    },
    "worker_state": {
        "worker_state_worker_select": "SELECT",
        "worker_state_worker_insert": "INSERT",
        "worker_state_worker_update": "UPDATE",
        "worker_state_platform_select": "SELECT",
    },
    # A public directory: any tenant reads it; a carrier writes only its own row.
    "carrier_directory": {
        "carrier_directory_select": "SELECT",
        "carrier_directory_insert": "INSERT",
        "carrier_directory_update": "UPDATE",
        "carrier_directory_delete": "DELETE",
    },
    "registration_applications": {
        "registration_applications_select": "SELECT",
        "registration_applications_insert": "INSERT",
        "registration_applications_update": "UPDATE",
    },
}

# Policies that deliberately expose rows to tenants other than the owner.
# The platform_* policies are limited to disputed contracts (see 0007 and 0009).
CROSS_TENANT_SELECT = {
    "match_candidates_select",
    "carrier_directory_select",
    "contracts_platform_select",
    "contract_events_platform_select",
    "shipments_platform_select",
    "shipment_events_platform_select",
    "delivery_proofs_platform_select",
    "contract_compliance_platform_select",
    # Read-only, and only for the worker process (0012).
    "contracts_worker_select",
    "contract_events_worker_select",
    "shipments_worker_select",
    "shipment_events_worker_select",
}


async def tables_without_forced_rls(connection: AsyncConnection) -> list[str]:
    rows = await connection.execute(
        text(
            """
            SELECT c.relname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'r'
              AND NOT (c.relrowsecurity AND c.relforcerowsecurity)
            ORDER BY c.relname
            """
        )
    )
    return [r[0] for r in rows if r[0] not in RLS_EXEMPT]


async def _policies(connection: AsyncConnection) -> dict[str, dict[str, tuple[str, str | None]]]:
    rows = await connection.execute(
        text(
            "SELECT tablename, policyname, cmd, qual, with_check "
            "FROM pg_policies WHERE schemaname = 'public'"
        )
    )
    found: dict[str, dict[str, tuple[str, str | None]]] = {}
    for table, name, cmd, qual, with_check in rows:
        found.setdefault(table, {})[name] = (cmd, qual or with_check)
    return found


@pytest.mark.asyncio
async def test_every_public_table_has_enabled_and_forced_rls(db_env) -> None:
    async with db_env.engine.connect() as connection:
        assert await tables_without_forced_rls(connection) == []


@pytest.mark.asyncio
async def test_introspection_detects_a_table_without_rls(db_env) -> None:
    """The gate must fail for a scratch table that skips RLS (it proves the check bites)."""
    async with db_env.engine.begin() as connection:
        await connection.execute(text("CREATE TABLE scratch_no_rls (id int)"))
        try:
            assert await tables_without_forced_rls(connection) == ["scratch_no_rls"]
        finally:
            await connection.execute(text("DROP TABLE scratch_no_rls"))


@pytest.mark.asyncio
async def test_policy_set_is_exactly_the_expected_one(db_env) -> None:
    async with db_env.engine.connect() as connection:
        found = await _policies(connection)
    assert {t: {n: c for n, (c, _) in p.items()} for t, p in found.items()} == EXPECTED_POLICIES


@pytest.mark.asyncio
async def test_no_policy_is_unconditional(db_env) -> None:
    """A bare ``true`` predicate would disable isolation for that command."""
    async with db_env.engine.connect() as connection:
        found = await _policies(connection)
    for table, policies in found.items():
        for name, (_, expression) in policies.items():
            assert expression is not None, f"{table}.{name} has no predicate"
            assert expression.strip().strip("()").lower() != "true", f"{table}.{name} is 'true'"


@pytest.mark.asyncio
async def test_only_allow_listed_policies_open_rows_to_other_tenants(db_env) -> None:
    """Every SELECT policy must be bound to the caller's tenant unless allow-listed."""
    async with db_env.engine.connect() as connection:
        found = await _policies(connection)
    for table, policies in found.items():
        for name, (cmd, expression) in policies.items():
            if cmd != "SELECT" or name in CROSS_TENANT_SELECT:
                continue
            assert expression and re.search(r"app\.tenant_id", expression), (
                f"{table}.{name} is not tenant-bound"
            )


@pytest.mark.asyncio
async def test_match_candidates_public_policy_only_shows_verified_rows(db_env) -> None:
    async with db_env.engine.connect() as connection:
        found = await _policies(connection)
    expression = found["match_candidates"]["match_candidates_select"][1] or ""
    assert "VERIFIED" in expression and "KYC_VERIFIED" in expression


@pytest.mark.asyncio
async def test_runtime_role_is_not_superuser_and_cannot_bypass_rls(db_env) -> None:
    """The app role may own tables (FORCE RLS applies to owners) but must not bypass RLS."""
    async with db_env.engine.connect() as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
                )
            )
        ).one()
    assert row.rolsuper is False
    assert row.rolbypassrls is False
