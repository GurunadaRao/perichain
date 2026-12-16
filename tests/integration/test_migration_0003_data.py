"""Phase 1a: migration 0003 on a database that already holds users (not just an empty one)."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text

from tests.conftest import alembic_downgrade, alembic_upgrade_head

pytestmark = pytest.mark.integration

TENANT = uuid.UUID("11111111-1111-1111-1111-111111111111")
BEFORE = "0002_matching_read_model"

INSERT_USER = text(
    """
    INSERT INTO users (id, tenant_id, email, hashed_password, full_name, phone_number, country,
        role, status, verification_status, is_email_verified, is_phone_verified,
        failed_login_attempts, created_at, updated_at)
    VALUES (:id, :tenant, :email, 'x', 'Legacy', :phone, 'IN', 'FARMER', :status, 'PENDING',
        :email_ok, :phone_ok, 0, now(), now())
    """
)


async def _legacy_users(db_env, rows: list[dict]) -> None:
    """Rewinds to the pre-0003 schema and inserts users as the old code would have."""
    url = db_env.engine.url.render_as_string(hide_password=False)
    await asyncio.to_thread(alembic_downgrade, url, BEFORE)
    async with db_env.engine.begin() as connection:
        await connection.execute(text("SELECT set_config('app.scope', 'system', true)"))
        await connection.execute(
            text(
                "INSERT INTO tenants (id, name, status, settings, created_at, updated_at) "
                "VALUES (:id, 'Legacy', 'ACTIVE', '{}', now(), now())"
            ),
            {"id": TENANT},
        )
        for row in rows:
            await connection.execute(INSERT_USER, {"tenant": TENANT, **row})


def _row(email: str, phone: str, status="PENDING_VERIFICATION", email_ok=False, phone_ok=False):
    return {
        "id": uuid.uuid4(),
        "email": email,
        "phone": phone,
        "status": status,
        "email_ok": email_ok,
        "phone_ok": phone_ok,
    }


@pytest.mark.asyncio
async def test_existing_users_get_normalised_phones_and_a_backfilled_application(db_env) -> None:
    rows = [
        _row("a@example.com", "09812345678", status="ACTIVE", email_ok=True, phone_ok=True),
        _row("b@example.com", "+91 98123 45679", email_ok=True),
        _row("c@example.com", "919812345680"),
        _row("d@example.com", "+14155550123", phone_ok=True),
    ]
    await _legacy_users(db_env, rows)

    url = db_env.engine.url.render_as_string(hide_password=False)
    await asyncio.to_thread(alembic_upgrade_head, url)

    async with db_env.engine.begin() as connection:
        await connection.execute(text("SELECT set_config('app.scope', 'system', true)"))
        phones = dict(
            (await connection.execute(text("SELECT email, phone_number FROM users"))).all()
        )
        await connection.execute(text("SELECT set_config('app.scope', 'platform', true)"))
        steps = dict(
            (
                await connection.execute(
                    text(
                        "SELECT u.email, a.step FROM registration_applications a "
                        "JOIN users u ON u.id = a.user_id"
                    )
                )
            ).all()
        )
    assert phones == {
        "a@example.com": "+919812345678",
        "b@example.com": "+919812345679",
        "c@example.com": "+919812345680",
        "d@example.com": "+14155550123",
    }
    assert steps == {
        "a@example.com": "APPROVED",
        "b@example.com": "EMAIL_VERIFIED",
        "c@example.com": "STEP1_DONE",
        "d@example.com": "PHONE_VERIFIED",
    }


@pytest.mark.asyncio
async def test_shared_numbers_abort_the_migration_with_a_readable_list(db_env) -> None:
    first = _row("one@example.com", "09812345678")
    second = _row("two@example.com", "+919812345678")  # same number, other spelling
    await _legacy_users(db_env, [first, second])

    url = db_env.engine.url.render_as_string(hide_password=False)
    with pytest.raises(RuntimeError) as failure:
        await asyncio.to_thread(alembic_upgrade_head, url)

    message = str(failure.value)
    assert str(first["id"]) in message and str(second["id"]) in message
    assert "+919812345678" not in message  # the number itself is masked
    assert "5678" in message
    # Nothing was half-applied: still at the previous revision, no new table.
    async with db_env.engine.connect() as connection:
        version = await connection.scalar(text("SELECT version_num FROM alembic_version"))
        tables = {
            r[0]
            for r in await connection.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
        }
    assert version == BEFORE
    assert "registration_applications" not in tables
