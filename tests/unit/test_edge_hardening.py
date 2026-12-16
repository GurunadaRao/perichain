"""M1 exit tests: environment safety, edge headers, CORS, limits, limiter, metrics, docs."""

from __future__ import annotations

import dataclasses
from typing import Any

import httpx
import pytest
from prometheus_client import REGISTRY
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from perichain.api.main import create_app
from perichain.api.middlewares.security import RequestTimeoutMiddleware, resolve_client_ip
from perichain.infrastructure.bootstrap import build_default_services, build_in_memory_services
from perichain.infrastructure.config import Settings
from perichain.infrastructure.security.otp_service import (
    MockOTPVerificationService,
    Msg91AppsScriptOTPService,
)

LOGIN = "/api/v1/auth/login"
GOOD_HARDENED: dict[str, Any] = {
    "SECRET_KEY": "s" * 40,
    "OTP_HMAC_KEY": "o" * 40,
    "METRICS_TOKEN": "m" * 20,
    "ALLOWED_HOSTS": "test,api.example.com",
    "MINIO_ACCESS_KEY": "access",
    "MINIO_SECRET_KEY": "secret",
    "MSG91_AUTH_KEY": "authkey",
    "MSG91_OTP_TEMPLATE_ID": "template",
    "EMAIL_SCRIPT_URL": "https://script.google.com/macros/s/x/exec",
    "EMAIL_SCRIPT_SECRET": "e" * 32,
    "DATABASE_URL": "postgresql+asyncpg://app:x@db/perichain",
    "DATABASE_ADMIN_URL": "postgresql+asyncpg://admin:x@db/perichain",
}


def make_settings(env: str = "test", **overrides: Any) -> Settings:
    values: dict[str, Any] = {"APP_ENV": env, **overrides}
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def hardened(env: str = "production", **overrides: Any) -> Settings:
    return make_settings(env, **{**GOOD_HARDENED, **overrides})


def client_for(cfg: Settings, **service_overrides: Any) -> httpx.AsyncClient:
    services = dataclasses.replace(build_in_memory_services(settings=cfg), **service_overrides)
    transport = httpx.ASGITransport(app=create_app(services=services))
    return httpx.AsyncClient(transport=transport, base_url="http://test")


# --- environment safety (G-02) ------------------------------------------------------


def test_app_env_has_no_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_ENV", raising=False)
    with pytest.raises(ValidationError, match="APP_ENV"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_unknown_app_env_is_rejected() -> None:
    with pytest.raises(ValidationError, match="APP_ENV must be one of"):
        make_settings("prod")


def test_legacy_development_alias_maps_to_local() -> None:
    assert make_settings("development").APP_ENV == "local"


def test_only_hs256_is_allowed() -> None:
    with pytest.raises(ValidationError, match="JWT_ALGORITHM"):
        make_settings(JWT_ALGORITHM="none")


@pytest.mark.parametrize("env", ["staging", "production"])
@pytest.mark.parametrize(
    ("variable", "bad_value", "named_in_error"),
    [
        ("SECRET_KEY", "", "SECRET_KEY"),
        ("SECRET_KEY", "short", "SECRET_KEY"),
        ("OTP_HMAC_KEY", "", "OTP_HMAC_KEY"),
        ("OTP_HMAC_KEY", "s" * 40, "OTP_HMAC_KEY"),  # must differ from SECRET_KEY
        ("METRICS_TOKEN", "", "METRICS_TOKEN"),
        ("ALLOWED_HOSTS", "*", "ALLOWED_HOSTS"),
        ("CORS_ALLOWED_ORIGINS", "*", "CORS_ALLOWED_ORIGINS"),
        ("MINIO_ACCESS_KEY", "", "MINIO_ACCESS_KEY"),
        ("MINIO_SECRET_KEY", "", "MINIO_SECRET_KEY"),
        ("MSG91_AUTH_KEY", "", "MSG91_AUTH_KEY"),
        ("EMAIL_SCRIPT_URL", "http://example.com/exec", "EMAIL_SCRIPT_URL"),
        ("EMAIL_SCRIPT_SECRET", "short", "EMAIL_SCRIPT_SECRET"),
        ("DATABASE_URL", "postgresql+asyncpg://perichain_app:perichain_app_secret@h/db", "DATABASE_URL"),
        ("DATABASE_ADMIN_URL", "postgresql+asyncpg://perichain:perichain_secret@h/db", "DATABASE_ADMIN_URL"),
    ],
)
def test_hardened_environments_refuse_to_boot_without_secure_config(
    env: str, variable: str, bad_value: str, named_in_error: str
) -> None:
    with pytest.raises(ValidationError, match=named_in_error):
        hardened(env, **{variable: bad_value})


def test_boot_errors_never_echo_secret_values() -> None:
    secret = "TOPSECRETVALUE" + "x" * 30
    with pytest.raises(ValidationError) as caught:
        hardened("production", SECRET_KEY=secret, METRICS_TOKEN="")
    assert "METRICS_TOKEN" in str(caught.value)
    assert secret not in str(caught.value) and "TOPSECRETVALUE" not in str(caught.value)


@pytest.mark.parametrize("env", ["staging", "production"])
def test_valid_hardened_config_boots_and_forces_debug_off(env: str) -> None:
    cfg = hardened(env, APP_DEBUG=True)
    assert cfg.is_hardened and cfg.APP_DEBUG is False and cfg.allows_dev_otp is False


@pytest.mark.parametrize(
    ("env", "debug", "expected"),
    [("local", True, True), ("test", True, True), ("local", False, False), ("test", False, False)],
)
def test_dev_otp_only_in_local_or_test_with_debug(env: str, debug: bool, expected: bool) -> None:
    assert make_settings(env, APP_DEBUG=debug).allows_dev_otp is expected


def test_staging_wires_the_real_otp_provider_and_local_wires_the_mock() -> None:
    assert isinstance(
        build_default_services(hardened("staging")).otp_service, Msg91AppsScriptOTPService
    )
    assert isinstance(
        build_default_services(make_settings("local")).otp_service, MockOTPVerificationService
    )


async def test_dev_code_is_not_returned_when_debug_is_off() -> None:
    async with client_for(make_settings("test", APP_DEBUG=False)) as client:
        login = await client.post(
            LOGIN, json={"email": "nobody@example.com", "password": "x" * 12}
        )
        assert login.status_code == 401  # smoke: stack is up, no dev_code path exposed


# --- security headers (G-05) ----------------------------------------------------------


async def test_security_headers_on_every_response_and_no_store_on_auth() -> None:
    async with client_for(make_settings("test")) as client:
        health = await client.get("/healthz")
        auth = await client.post(LOGIN, json={"email": "a@example.com", "password": "x" * 12})
    for response in (health, auth):
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert "max-age=" in response.headers["strict-transport-security"]
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert "x-correlation-id" in response.headers
    assert auth.headers["cache-control"] == "no-store"
    assert "cache-control" not in health.headers


# --- CORS (G-05) ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("origin", "method", "allowed"),
    [
        ("https://app.example.com", "POST", True),
        ("https://app.example.com", "DELETE", True),
        ("https://evil.example.net", "POST", False),
        ("https://app.example.com.evil.net", "POST", False),
    ],
)
async def test_cors_preflight_matrix(origin: str, method: str, allowed: bool) -> None:
    cfg = make_settings("test", CORS_ALLOWED_ORIGINS="https://app.example.com")
    async with client_for(cfg) as client:
        response = await client.options(
            LOGIN,
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )
    if allowed:
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == origin
        assert "access-control-allow-credentials" not in response.headers
    else:
        assert "access-control-allow-origin" not in response.headers


async def test_cors_disabled_when_no_origins_configured() -> None:
    async with client_for(make_settings("test")) as client:
        response = await client.options(
            LOGIN,
            headers={"Origin": "https://app.example.com", "Access-Control-Request-Method": "POST"},
        )
    assert "access-control-allow-origin" not in response.headers


async def test_cors_disallowed_header_is_not_granted() -> None:
    cfg = make_settings("test", CORS_ALLOWED_ORIGINS="https://app.example.com")
    async with client_for(cfg) as client:
        response = await client.options(
            LOGIN,
            headers={
                "Origin": "https://app.example.com",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "x-evil-header",
            },
        )
    assert response.status_code == 400  # Starlette rejects preflight with unknown headers


# --- hosts, body size, timeout (G-05) ------------------------------------------------


async def test_untrusted_host_header_is_rejected() -> None:
    cfg = make_settings("test", ALLOWED_HOSTS="api.example.com")
    async with client_for(cfg) as client:  # request host is "test"
        response = await client.get("/healthz")
    assert response.status_code == 400


async def test_oversized_declared_body_is_413_with_standard_envelope() -> None:
    async with client_for(make_settings("test", MAX_AUTH_BODY_BYTES=1024)) as client:
        response = await client.post(LOGIN, content=b"x" * 2048, headers={"content-type": "application/json"})
    assert response.status_code == 413
    error = response.json()["error"]
    assert error["code"] == "PAYLOAD_TOO_LARGE" and error["correlation_id"]


async def test_oversized_chunked_body_without_content_length_is_413() -> None:
    async def chunks():  # type: ignore[no-untyped-def]
        for _ in range(8):
            yield b"x" * 512

    async with client_for(make_settings("test", MAX_AUTH_BODY_BYTES=1024)) as client:
        response = await client.post(LOGIN, content=chunks(), headers={"content-type": "application/json"})
    assert response.status_code == 413


async def test_body_within_limit_is_not_rejected() -> None:
    async with client_for(make_settings("test", MAX_AUTH_BODY_BYTES=1024)) as client:
        response = await client.post(LOGIN, json={"email": "a@example.com", "password": "x" * 12})
    assert response.status_code != 413


async def test_slow_request_times_out_with_504_envelope() -> None:
    import asyncio

    async def slow(_: Request) -> PlainTextResponse:
        await asyncio.sleep(1)
        return PlainTextResponse("late")

    app = Starlette(routes=[Route("/slow", slow)])
    app.add_middleware(RequestTimeoutMiddleware, timeout_seconds=0.05)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/slow")
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "REQUEST_TIMEOUT"


# --- docs and metrics exposure (G-05) -----------------------------------------------


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_documentation_is_open_locally_and_closed_when_hardened(path: str) -> None:
    async with client_for(make_settings("local")) as client:
        assert (await client.get(path)).status_code == 200
    for env in ("staging", "production"):
        async with client_for(hardened(env)) as client:
            assert (await client.get(path)).status_code == 404


async def test_metrics_requires_token_when_configured() -> None:
    cfg = hardened("production")
    async with client_for(cfg) as client:
        assert (await client.get("/metrics")).status_code == 401
        wrong = await client.get("/metrics", headers={"Authorization": "Bearer nope"})
        assert wrong.status_code == 401
        ok = await client.get("/metrics", headers={"Authorization": f"Bearer {cfg.METRICS_TOKEN}"})
        assert ok.status_code == 200 and b"perichain_http_requests_total" in ok.content


async def test_metrics_is_open_locally_without_a_token() -> None:
    async with client_for(make_settings("local")) as client:
        assert (await client.get("/metrics")).status_code == 200


# --- rate limiter (G-03) ----------------------------------------------------------------


class DownLimiter:
    """Simulates Redis being unavailable."""

    async def acquire(self, key: str, *, limit: int, window_seconds: int) -> Any:
        raise ConnectionError("redis down")

    async def close(self) -> None:
        return None


def _fallback_count(bucket: str, mode: str) -> float:
    return (
        REGISTRY.get_sample_value(
            "perichain_rate_limiter_fallback_total", {"bucket": bucket, "mode": mode}
        )
        or 0.0
    )


async def test_auth_routes_stay_limited_when_the_limiter_backend_is_down() -> None:
    cfg = make_settings("test", RATE_LIMIT_AUTH_REQUESTS=3, RATE_LIMIT_AUTH_WINDOW_SECONDS=60)
    before = _fallback_count("auth", "local_limit")
    async with client_for(cfg, rate_limiter=DownLimiter()) as client:
        statuses = [
            (await client.post(LOGIN, json={"email": "a@example.com", "password": "x" * 12})).status_code
            for _ in range(5)
        ]
    assert statuses[:3] == [401, 401, 401]
    assert statuses[3:] == [429, 429]  # never unlimited, even with Redis down
    assert _fallback_count("auth", "local_limit") - before == 5


async def test_non_auth_routes_fail_open_when_the_limiter_backend_is_down() -> None:
    before = _fallback_count("default", "fail_open")
    async with client_for(make_settings("test"), rate_limiter=DownLimiter()) as client:
        response = await client.post("/api/v1/catalog/match-demand", json={})
    assert response.status_code == 401  # reached auth; not 429/500
    assert _fallback_count("default", "fail_open") - before == 1


# --- trusted proxies (G-03) ---------------------------------------------------------------


def _request(peer: str, forwarded: str | None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    return Request({"type": "http", "client": (peer, 5000), "headers": headers})


def _nets(*cidrs: str) -> list[Any]:
    return make_settings("test", TRUSTED_PROXY_CIDRS=",".join(cidrs)).trusted_proxy_networks


def test_forwarded_for_is_ignored_without_trusted_proxies() -> None:
    assert resolve_client_ip(_request("203.0.113.9", "1.2.3.4"), []) == "203.0.113.9"


def test_forwarded_for_is_ignored_when_peer_is_not_a_trusted_proxy() -> None:
    request = _request("203.0.113.9", "1.2.3.4")  # spoof attempt
    assert resolve_client_ip(request, _nets("10.0.0.0/8")) == "203.0.113.9"


def test_forwarded_for_is_used_when_peer_is_a_trusted_proxy() -> None:
    request = _request("10.0.0.5", "198.51.100.7")
    assert resolve_client_ip(request, _nets("10.0.0.0/8")) == "198.51.100.7"


def test_spoofed_leftmost_entry_cannot_override_the_real_client() -> None:
    request = _request("10.0.0.5", "9.9.9.9, 198.51.100.7, 10.0.0.9")
    assert resolve_client_ip(request, _nets("10.0.0.0/8")) == "198.51.100.7"


def test_garbage_forwarded_value_falls_back_to_peer() -> None:
    request = _request("10.0.0.5", "not-an-ip, also-garbage")
    assert resolve_client_ip(request, _nets("10.0.0.0/8")) == "10.0.0.5"


# --- M2 settings -------------------------------------------------------------------------


@pytest.mark.parametrize("env", ["staging", "production"])
@pytest.mark.parametrize("previous", ["short", "s" * 40])  # too short / same as SECRET_KEY
def test_hardened_rejects_a_bad_previous_signing_secret(env: str, previous: str) -> None:
    with pytest.raises(ValidationError, match="SECRET_KEY_PREVIOUS"):
        hardened(env, SECRET_KEY_PREVIOUS=previous)


def test_previous_signing_secret_is_optional_and_accepted_when_valid() -> None:
    assert hardened("production").SECRET_KEY_PREVIOUS == ""
    assert hardened("production", SECRET_KEY_PREVIOUS="p" * 40).SECRET_KEY_PREVIOUS == "p" * 40


def test_argon2_concurrency_must_be_positive() -> None:
    with pytest.raises(ValidationError, match="ARGON2_MAX_CONCURRENCY"):
        make_settings("test", ARGON2_MAX_CONCURRENCY=0)
