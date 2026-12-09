"""M2 exit tests on real PostgreSQL + Redis.

These cover what in-memory doubles cannot: the lockout must survive the request
transaction rolling back on the HTTP error (F-01), counters have real Redis TTLs, the
tenant-status check works through row-level security, and refresh rotation is atomic.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import update

from perichain.application.common.context import (
    SCOPE_PLATFORM,
    bind_request_context,
    restore_request_context,
)
from perichain.infrastructure.database.engine import apply_rls_context
from perichain.infrastructure.database.models import TenantModel
from tests.helpers import register_payload

PREFIX = "/api/v1/auth"
PASSWORD = "StrongPassword!234"

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _register(client: httpx.AsyncClient, email: str) -> dict[str, Any]:
    response = await client.post(
        f"{PREFIX}/register", json=register_payload(email=email, tenant_name=f"T {email}")
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _login(client: httpx.AsyncClient, email: str, password: str = PASSWORD) -> httpx.Response:
    return await client.post(f"{PREFIX}/login", json={"email": email, "password": password})


async def test_lockout_survives_the_rolled_back_request_on_real_postgres(db_env: Any) -> None:
    """Regression for F-01: the failure counter used to be written inside the request
    transaction, which the HTTP error then rolled back, so the lock never engaged."""
    client: httpx.AsyncClient = db_env.client
    await _register(client, "lock-it@example.com")
    for _ in range(5):
        assert (await _login(client, "lock-it@example.com", "wrong-password-123")).status_code == 401
    locked = await _login(client, "lock-it@example.com")  # correct password
    assert locked.status_code == 429
    assert locked.json()["error"]["code"] == "LOGIN_TEMPORARILY_LOCKED"


async def test_lockout_counters_are_real_redis_keys_with_a_bounded_ttl(db_env: Any) -> None:
    client: httpx.AsyncClient = db_env.client
    await _register(client, "ttl@example.com")
    await _login(client, "ttl@example.com", "wrong-password-123")
    keys = [key async for key in db_env.redis.scan_iter(match="*auth:login:*")]
    assert len(keys) == 2  # per-(client,email) and per-email counters
    for key in keys:
        ttl = await db_env.redis.ttl(key)
        assert 0 < ttl <= 15 * 60


async def test_suspended_tenant_is_denied_through_row_level_security(db_env: Any) -> None:
    client: httpx.AsyncClient = db_env.client
    registered = await _register(client, "tenant-susp@example.com")
    first = await _login(client, "tenant-susp@example.com")
    assert first.status_code == 200  # proves tenants are readable in the login scope

    tokens = bind_request_context(correlation_id="suspend-tenant", scope=SCOPE_PLATFORM)
    try:
        async with db_env.session_factory() as session:
            # Suspending a tenant is a platform-admin action (RLS allows no other scope).
            await apply_rls_context(session, tenant_id=None, scope=SCOPE_PLATFORM)
            result = await session.execute(
                update(TenantModel)
                .where(TenantModel.id == uuid.UUID(str(registered["tenant_id"])))
                .values(status="SUSPENDED")
            )
            assert result.rowcount == 1  # RLS filters silently: never pass on a no-op
            await session.commit()
    finally:
        restore_request_context(tokens)

    denied = await _login(client, "tenant-susp@example.com")
    assert denied.status_code == 401
    assert denied.json()["error"]["code"] == "INVALID_CREDENTIALS"
    refresh = await client.post(
        f"{PREFIX}/refresh", json={"refresh_token": first.json()["refresh_token"]}
    )
    assert refresh.status_code == 403


async def test_concurrent_refresh_on_real_redis_has_exactly_one_winner(db_env: Any) -> None:
    client: httpx.AsyncClient = db_env.client
    await _register(client, "race@example.com")
    refresh_token = (await _login(client, "race@example.com")).json()["refresh_token"]
    responses = await asyncio.gather(
        *[client.post(f"{PREFIX}/refresh", json={"refresh_token": refresh_token}) for _ in range(2)]
    )
    codes = sorted(r.status_code for r in responses)
    assert codes[0] == 200 and codes[1] == 401


async def test_logout_all_on_the_real_stack(db_env: Any) -> None:
    client: httpx.AsyncClient = db_env.client
    await _register(client, "everywhere@example.com")
    sessions = [(await _login(client, "everywhere@example.com")).json() for _ in range(2)]
    headers = [{"Authorization": f"Bearer {s['access_token']}"} for s in sessions]
    assert (await client.post(f"{PREFIX}/logout-all", headers=headers[0])).status_code == 204
    for header in headers:
        denied = await client.get(f"{PREFIX}/me", headers=header)
        assert denied.status_code == 401 and denied.json()["error"]["code"] == "TOKEN_REVOKED"


async def test_concurrent_logins_do_not_stall_other_requests(db_env: Any) -> None:
    """Argon2 runs in worker threads: while several logins hash, /healthz stays fast."""
    client: httpx.AsyncClient = db_env.client
    await _register(client, "busy@example.com")

    logins = [asyncio.create_task(_login(client, "busy@example.com")) for _ in range(6)]
    await asyncio.sleep(0.02)  # let the hashing start
    samples: list[float] = []
    while not all(task.done() for task in logins):
        started = time.perf_counter()
        assert (await client.get("/healthz")).status_code == 200
        samples.append(time.perf_counter() - started)
        await asyncio.sleep(0.01)
    results = await asyncio.gather(*logins)
    assert all(r.status_code == 200 for r in results)
    # A blocked loop slows every probe; one slow probe is just machine load.
    median = sorted(samples)[len(samples) // 2] if samples else 0.0
    assert median < 0.25, f"/healthz median {median:.3f}s while logins were hashing"
