"""Docker-backed integration coverage: real PostgreSQL RLS and Redis token state."""

from __future__ import annotations

import asyncio
import uuid

import httpx
import pytest
from sqlalchemy import select, text, update

from perichain.application.common.context import (
    SCOPE_TENANT,
    bind_request_context,
    restore_request_context,
)
from perichain.domain.common.events import AuditAction, AuditEvent
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.infrastructure.cache.cache import RedisCache
from perichain.infrastructure.cache.rate_limiter import RedisRateLimiter
from perichain.infrastructure.database.engine import apply_rls_context
from perichain.infrastructure.database.models import AuditEventModel, UserModel
from perichain.infrastructure.persistence.audit_sinks import GENESIS_HASH, SQLAlchemyAuditSink
from perichain.infrastructure.persistence.sqlalchemy_repositories import SQLAlchemyUserRepository
from tests.helpers import register_payload

PREFIX = "/api/v1/auth"


async def _register(client: httpx.AsyncClient, *, email: str, tenant: str) -> dict[str, object]:
    response = await client.post(
        f"{PREFIX}/register", json=register_payload(email=email, tenant_name=tenant)
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_runtime_db_role_cannot_bypass_rls(db_env) -> None:
    """A superuser/BYPASSRLS role silently disables every RLS policy."""
    async with db_env.engine.connect() as connection:
        row = (
            await connection.execute(
                text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
            )
        ).one()
    assert row.rolsuper is False
    assert row.rolbypassrls is False


@pytest.mark.integration
@pytest.mark.asyncio
async def test_rls_blocks_cross_tenant_user_read_and_update(db_env) -> None:
    tenant_a = await _register(db_env.client, email="rls-a@example.com", tenant="RLS Farm A")
    tenant_b = await _register(db_env.client, email="rls-b@example.com", tenant="RLS Farm B")
    tenant_a_id = uuid.UUID(str(tenant_a["tenant_id"]))
    tenant_b_id = uuid.UUID(str(tenant_b["tenant_id"]))
    user_b_id = uuid.UUID(str(tenant_b["user_id"]))

    tokens = bind_request_context(
        correlation_id="rls-integration", tenant_id=tenant_a_id, scope=SCOPE_TENANT
    )
    try:
        async with db_env.session_factory() as session:
            await apply_rls_context(session, tenant_id=tenant_a_id, scope=SCOPE_TENANT)
            repo = SQLAlchemyUserRepository(session)
            assert await repo.get_by_id(tenant_b_id, user_b_id) is None

            tamper = await session.execute(
                update(UserModel).where(UserModel.tenant_id == tenant_b_id).values(full_name="TAMPERED")
            )
            assert tamper.rowcount == 0

            visible_tenants = {
                row[0] for row in (await session.execute(select(UserModel.tenant_id))).all()
            }
            assert visible_tenants == {tenant_a_id}
            await session.rollback()
    finally:
        restore_request_context(tokens)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_audit_chain_uses_sequential_locked_head(db_env) -> None:
    registered = await _register(db_env.client, email="audit@example.com", tenant="Audit Farm")
    tenant_id = uuid.UUID(str(registered["tenant_id"]))

    tokens = bind_request_context(
        correlation_id="audit-integration", tenant_id=tenant_id, scope=SCOPE_TENANT
    )
    try:
        async with db_env.session_factory() as session:
            await apply_rls_context(session, tenant_id=tenant_id, scope=SCOPE_TENANT)
            rows = (
                await session.execute(
                    select(AuditEventModel).order_by(AuditEventModel.sequence.asc())
                )
            ).scalars().all()
            # TENANT_CREATED, USER_REGISTERED, ONBOARDING_STEP_COMPLETED (STEP1_DONE)
            assert [row.sequence for row in rows] == [1, 2, 3]
            assert rows[0].previous_hash == GENESIS_HASH
            assert rows[1].previous_hash == rows[0].hash
            assert rows[2].previous_hash == rows[1].hash

            fork = AuditEvent.create(
                tenant_id=tenant_id,
                actor_user_id=None,
                action=AuditAction.USER_REGISTERED,
                entity_type="User",
                entity_id=None,
                correlation_id="forked-chain",
                previous_hash=GENESIS_HASH,
                sequence=1,
            )
            with pytest.raises(InvariantViolationException):
                await SQLAlchemyAuditSink(session).append(fork)
            await session.rollback()
    finally:
        restore_request_context(tokens)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_concurrent_refresh_consumes_token_once(db_env) -> None:
    await _register(db_env.client, email="refresh-race@example.com", tenant="Refresh Race Farm")
    login = await db_env.client.post(
        f"{PREFIX}/login",
        json={"email": "refresh-race@example.com", "password": "StrongPassword!234"},
    )
    assert login.status_code == 200, login.text
    refresh_token = str(login.json()["refresh_token"])

    first, second = await asyncio.gather(
        db_env.client.post(f"{PREFIX}/refresh", json={"refresh_token": refresh_token}),
        db_env.client.post(f"{PREFIX}/refresh", json={"refresh_token": refresh_token}),
    )
    statuses = sorted((first.status_code, second.status_code))
    assert statuses == [200, 401]

    losing = first if first.status_code == 401 else second
    assert losing.json()["error"]["code"] in {"TOKEN_REVOKED", "INVALID_CREDENTIALS"}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_password_reset_writes_through_rls(db_env) -> None:
    """The public route has no tenant, yet must update the user and append to its audit chain."""
    email = "reset@example.com"
    await _register(db_env.client, email=email, tenant="Reset Farm")
    sent = await db_env.client.post(f"{PREFIX}/password/forgot", json={"email": email})
    reset = await db_env.client.post(
        f"{PREFIX}/password/reset",
        json={"email": email, "code": sent.json()["dev_code"], "new_password": "a-brand-new-passphrase"},
    )
    assert reset.status_code == 204, reset.text
    login = await db_env.client.post(
        f"{PREFIX}/login", json={"email": email, "password": "a-brand-new-passphrase"}
    )
    assert login.status_code == 200, login.text


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redis_counter_increment_is_atomic(db_env) -> None:
    cache = RedisCache(db_env.settings.REDIS_URL)
    try:
        key = f"test:counter:{uuid.uuid4().hex}"
        results = await asyncio.gather(*(cache.incr_with_ttl(key, 60) for _ in range(12)))
        assert sorted(results) == list(range(1, 13))
    finally:
        await cache.close()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redis_sliding_window_limiter_allows_only_budget(db_env) -> None:
    limiter = RedisRateLimiter(db_env.settings.REDIS_URL)
    try:
        key = f"test:limiter:{uuid.uuid4().hex}"
        decisions = await asyncio.gather(
            *(limiter.acquire(key, limit=5, window_seconds=60) for _ in range(12))
        )
        assert sum(decision.allowed for decision in decisions) == 5
        assert all(decision.remaining >= 0 for decision in decisions)
        assert all(decision.retry_after_seconds >= 0 for decision in decisions)
    finally:
        await limiter.close()
