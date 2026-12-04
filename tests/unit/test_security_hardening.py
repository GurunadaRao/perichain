from __future__ import annotations

import asyncio
import uuid

import httpx
import pytest

from perichain.api.main import create_app
from perichain.api.middlewares.correlation import normalize_correlation_id
from perichain.domain.common.exceptions import (
    AccountSuspendedException,
    InvalidStateTransitionException,
)
from perichain.domain.identity.models import UserStatus, UserVerificationStatus
from perichain.infrastructure.bootstrap import build_in_memory_services
from perichain.infrastructure.cache.cache import InMemoryCache
from perichain.infrastructure.cache.rate_limiter import InMemoryRateLimiter
from perichain.infrastructure.config import Settings
from tests.helpers import build_user, register_payload


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def test_correlation_id_is_validated() -> None:
    assert normalize_correlation_id("safe-id_123:abc") == "safe-id_123:abc"
    generated = normalize_correlation_id("bad value<>")
    assert uuid.UUID(generated)
    assert generated != "bad value<>"


@pytest.mark.asyncio
async def test_correlation_id_header_is_sanitized(app) -> None:
    async with _client(app) as client:
        response = await client.get("/healthz", headers={"X-Correlation-ID": "bad value<>"})
    assert response.status_code == 200
    assert response.headers["x-correlation-id"] != "bad value<>"


@pytest.mark.asyncio
async def test_in_memory_counter_increments_atomically() -> None:
    cache = InMemoryCache()
    results = await asyncio.gather(*(cache.incr_with_ttl("counter", 60) for _ in range(10)))
    assert sorted(results) == list(range(1, 11))


@pytest.mark.asyncio
async def test_sliding_window_limiter_enforces_limit() -> None:
    limiter = InMemoryRateLimiter()
    decisions = [await limiter.acquire("key", limit=2, window_seconds=60) for _ in range(3)]
    assert [decision.allowed for decision in decisions] == [True, True, False]
    assert decisions[0].remaining == 1
    assert decisions[2].retry_after_seconds > 0
    assert decisions[2].remaining == 0


@pytest.mark.asyncio
async def test_rate_limit_middleware_returns_standard_envelope_and_headers() -> None:
    cfg = Settings(RATE_LIMIT_REQUESTS=2, RATE_LIMIT_AUTH_REQUESTS=2)
    app = create_app(services=build_in_memory_services(settings=cfg))
    async with _client(app) as client:
        responses = [await client.get("/api/v1/auth/me") for _ in range(3)]
    assert [response.status_code for response in responses] == [401, 401, 429]
    rejected = responses[2]
    assert rejected.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
    assert rejected.headers["x-ratelimit-limit"] == "2"
    assert rejected.headers["retry-after"].isdigit()


@pytest.mark.asyncio
async def test_unauthenticated_response_advertises_bearer(app) -> None:
    async with _client(app) as client:
        response = await client.get("/api/v1/auth/me")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.asyncio
async def test_metrics_endpoint_exposes_red_metrics(app) -> None:
    async with _client(app) as client:
        await client.get("/healthz")
        response = await client.get("/metrics")
    assert response.status_code == 200
    assert "perichain_http_requests_total" in response.text
    assert "perichain_http_request_duration_seconds" in response.text


@pytest.mark.asyncio
async def test_readiness_reports_skipped_components_for_in_memory_wiring(app) -> None:
    async with _client(app) as client:
        response = await client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert set(body["components"]) == {"database", "redis", "minio"}
    assert all(component["status"] == "skipped" for component in body["components"].values())


@pytest.mark.asyncio
async def test_malformed_logout_body_is_validation_error(app) -> None:
    async with _client(app) as client:
        registered = await client.post("/api/v1/auth/register", json=register_payload())
        assert registered.status_code == 201
        logged_in = await client.post(
            "/api/v1/auth/login",
            json={"email": "rama@example.com", "password": "StrongPassword!234"},
        )
        assert logged_in.status_code == 200
        token = logged_in.json()["access_token"]
        response = await client.post(
            "/api/v1/auth/logout",
            content=b'{"refresh_token":',
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_identity_state_machine_rejects_illegal_transition() -> None:
    user = build_user()
    user.deactivate()
    assert user.status is UserStatus.DEACTIVATED
    with pytest.raises(InvalidStateTransitionException):
        user.suspend()


def test_rejected_verification_blocks_authentication() -> None:
    user = build_user()
    user.reject_verification()
    assert user.verification_status is UserVerificationStatus.REJECTED
    assert user.status is UserStatus.SUSPENDED
    with pytest.raises(AccountSuspendedException):
        user.ensure_can_authenticate()
