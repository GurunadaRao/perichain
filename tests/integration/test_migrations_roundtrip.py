"""Phase 0 gate: migrations are frozen DDL and round-trip cleanly.

* ``db_env`` has already run ``upgrade head`` on an empty database.
* Downgrading to base must leave only ``alembic_version`` (no orphan objects), which
  also proves the downgrades no longer rely on ``DROP TABLE ... CASCADE``.
* Re-upgrading must restore every table and the system tenant.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text

from tests.conftest import alembic_downgrade, alembic_upgrade_head

pytestmark = pytest.mark.integration

TABLES = {
    "tenants",
    "users",
    "audit_sequences",
    "audit_events",
    "match_candidates",
    "registration_applications",
    "business_profiles",
    "listings",
    "contracts",
    "contract_versions",
    "contract_events",
    "reservations",
    "shipments",
    "shipment_events",
    "delivery_proofs",
    "carrier_directory",
    "contract_compliance",
    "contract_settlements",
    "notification_cursors",
    "email_outbox",
    "worker_state",
}


async def _public_tables(engine) -> set[str]:
    async with engine.connect() as connection:
        rows = await connection.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        )
        return {r[0] for r in rows}


@pytest.mark.asyncio
async def test_downgrade_to_base_then_upgrade_round_trips(db_env) -> None:
    url = db_env.engine.url.render_as_string(hide_password=False)
    assert TABLES <= await _public_tables(db_env.engine)

    await asyncio.to_thread(alembic_downgrade, url, "base")
    assert await _public_tables(db_env.engine) == {"alembic_version"}

    await asyncio.to_thread(alembic_upgrade_head, url)
    assert TABLES <= await _public_tables(db_env.engine)


@pytest.mark.asyncio
async def test_system_tenant_is_seeded_by_the_migration(db_env) -> None:
    async with db_env.engine.begin() as connection:
        await connection.execute(
            text("SELECT set_config('app.scope', 'system', true)")
        )
        count = await connection.scalar(
            text("SELECT count(*) FROM tenants WHERE id = '00000000-0000-0000-0000-000000000000'")
        )
    assert count == 1


@pytest.mark.asyncio
async def test_migrations_do_not_import_live_models() -> None:
    """Frozen means frozen: a revision that imports models drifts with the code."""
    from pathlib import Path

    versions = Path(__file__).resolve().parents[2] / "migrations" / "versions"
    for path in sorted(versions.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        assert "infrastructure.database" not in source, f"{path.name} imports live models"
        assert "create_all" not in source, f"{path.name} uses create_all"


CONTRACT_TABLES = {"contracts", "contract_versions", "contract_events", "reservations"}


@pytest.mark.asyncio
async def test_0006_downgrades_to_0002_and_back_to_head(db_env) -> None:
    url = db_env.engine.url.render_as_string(hide_password=False)
    assert CONTRACT_TABLES <= await _public_tables(db_env.engine)

    await asyncio.to_thread(alembic_downgrade, url, "0002_matching_read_model")
    remaining = await _public_tables(db_env.engine)
    assert not CONTRACT_TABLES & remaining and "match_candidates" in remaining
    assert not {"listings", "business_profiles"} & remaining
    async with db_env.engine.connect() as connection:  # the trigger functions went with it
        functions = await connection.scalar(
            text("SELECT count(*) FROM pg_proc WHERE proname IN "
                 "('contracts_parties_immutable', 'reservations_only_status_changes')")
        )
    assert functions == 0

    await asyncio.to_thread(alembic_upgrade_head, url)
    assert CONTRACT_TABLES <= await _public_tables(db_env.engine)
