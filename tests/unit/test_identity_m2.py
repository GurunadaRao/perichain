"""M2 exit tests (no infrastructure): lockout, enumeration, timing, JWT attacks,
rotation, revocation and fail-closed behaviour."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import pytest
from argon2 import PasswordHasher

from perichain.api.main import create_app
from perichain.domain.common.exceptions import (
    AuthBackendUnavailableException,
    AuthenticationException,
    InvalidCredentialsException,
    TokenExpiredException,
    TokenRevokedException,
)
from perichain.domain.identity.value_objects import HashedPassword
from perichain.infrastructure.bootstrap import AppServices
from perichain.infrastructure.cache.cache import InMemoryCache
from perichain.infrastructure.security.password_hasher import Argon2idPasswordHasher
from perichain.infrastructure.security.token_service import (
    JwtTokenService,
    TokenServiceConfig,
    key_id,
)
from tests.helpers import approve_user, build_user, register_payload

PREFIX = "/api/v1/auth"
PASSWORD = "StrongPassword!234"
SECRET = "a" * 40
OTHER_SECRET = "b" * 40


# --- helpers ---------------------------------------------------------------------------


def client_from(app: Any, ip: str = "127.0.0.1") -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(ip, 4321))
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def register(client: httpx.AsyncClient, email: str) -> None:
    response = await client.post(
        f"{PREFIX}/register", json=register_payload(email=email, tenant_name=f"T {email}")
    )
    assert response.status_code == 201, response.text


async def login(client: httpx.AsyncClient, email: str, password: str = PASSWORD) -> httpx.Response:
    return await client.post(f"{PREFIX}/login", json={"email": email, "password": password})


def email_key(email: str) -> str:
    return f"auth:login:email:{hashlib.sha256(email.lower().encode()).hexdigest()[:32]}"


def make_token_service(
    cache: InMemoryCache | None = None, secret: str = SECRET, previous: tuple[str, ...] = ()
) -> JwtTokenService:
    config = TokenServiceConfig(
        secret=secret,
        algorithm="HS256",
        issuer="perichain",
        audience="perichain-api",
        access_token_expire_minutes=15,
        refresh_token_expire_days=7,
        previous_secrets=previous,
    )
    return JwtTokenService(config=config, cache=cache or InMemoryCache())


def forge(
    claims: dict[str, Any] | None = None,
    *,
    secret: str = SECRET,
    alg: str = "HS256",
    headers: dict[str, Any] | None = None,
    drop: tuple[str, ...] = (),
) -> str:
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(uuid.uuid4()),
        "tenant_id": str(uuid.uuid4()),
        "role": "FARMER",
        "permissions": [],
        "type": "access",
        "jti": uuid.uuid4().hex,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=5)).timestamp()),
        "iss": "perichain",
        "aud": "perichain-api",
    }
    payload.update(claims or {})
    for name in drop:
        payload.pop(name, None)
    return jwt.encode(payload, secret, algorithm=alg, headers=headers)


# --- password hashing: off the event loop, bounded, constant cost (F-04, F-05) ---------


async def test_hashing_does_not_block_the_event_loop() -> None:
    hasher = Argon2idPasswordHasher(max_concurrency=2)
    digest = await hasher.ahash("pw-for-loop-test")
    gaps: list[float] = []
    done = False

    async def ticker() -> None:
        last = time.perf_counter()
        while not done:
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    task = asyncio.create_task(ticker())
    results = await asyncio.gather(*[hasher.averify("pw-for-loop-test", digest) for _ in range(6)])
    done = True
    await task
    assert all(results)
    assert max(gaps) < 0.25, f"event loop stalled for {max(gaps):.3f}s"


async def test_hash_concurrency_is_bounded() -> None:
    class Counting(Argon2idPasswordHasher):
        current = 0
        peak = 0
        lock = threading.Lock()

        def verify(self, raw_password: str, hashed_password: HashedPassword) -> bool:
            with Counting.lock:
                Counting.current += 1
                Counting.peak = max(Counting.peak, Counting.current)
            time.sleep(0.05)
            with Counting.lock:
                Counting.current -= 1
            return True

    hasher = Counting(max_concurrency=2)
    digest = HashedPassword("$argon2id$v=19$m=65536,t=3,p=2$c2FsdHNhbHRzYWx0$aGFzaGhhc2g")
    await asyncio.gather(*[hasher.averify("x", digest) for _ in range(8)])
    assert Counting.peak <= 2


async def test_needs_rehash_flags_weaker_parameters_only() -> None:
    hasher = Argon2idPasswordHasher()
    weak = HashedPassword(PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash("pw"))
    assert hasher.needs_rehash(weak) is True
    assert hasher.needs_rehash(hasher.dummy_hash) is False


async def test_dummy_hash_is_stable_valid_and_never_matches() -> None:
    hasher = Argon2idPasswordHasher()
    assert hasher.dummy_hash is hasher.dummy_hash
    assert await hasher.averify("anything", hasher.dummy_hash) is False


async def test_unknown_email_still_costs_one_password_verification(services: AppServices) -> None:
    calls: list[HashedPassword] = []

    class Spy(Argon2idPasswordHasher):
        async def averify(self, raw_password: str, hashed_password: HashedPassword) -> bool:
            calls.append(hashed_password)
            return await super().averify(raw_password, hashed_password)

    spy = Spy()
    app = create_app(services=dataclasses.replace(services, password_hasher=spy))
    async with client_from(app) as client:
        response = await login(client, "ghost@example.com", "wrong-password-123")
    assert response.status_code == 401
    assert len(calls) == 1 and calls[0] is spy.dummy_hash


async def test_registering_an_existing_email_still_hashes(services: AppServices) -> None:
    hashed: list[str] = []

    class Spy(Argon2idPasswordHasher):
        async def ahash(self, raw_password: str) -> HashedPassword:
            hashed.append(raw_password)
            return await super().ahash(raw_password)

    app = create_app(services=dataclasses.replace(services, password_hasher=Spy()))
    async with client_from(app) as client:
        first = await client.post(
            f"{PREFIX}/register", json=register_payload(email="dup@example.com", tenant_name="One")
        )
        again = await client.post(
            f"{PREFIX}/register", json=register_payload(email="dup@example.com", tenant_name="Other")
        )
    # Parity: a taken email answers exactly like success (only the ids differ) ...
    assert first.status_code == again.status_code == 201
    assert first.json().keys() == again.json().keys()
    differing = {k for k in first.json() if first.json()[k] != again.json()[k]}
    assert differing == {"user_id", "tenant_id"}
    assert len(hashed) == 2  # ... and the duplicate paid the same hashing cost


# --- lockout (F-01, F-04, F-06, F-07) ------------------------------------------------


async def test_account_locks_after_max_failures_even_for_the_correct_password(app: Any) -> None:
    async with client_from(app) as client:
        await register(client, "lock@example.com")
        for _ in range(5):
            assert (await login(client, "lock@example.com", "wrong-password-123")).status_code == 401
        locked = await login(client, "lock@example.com")  # correct password
    assert locked.status_code == 429
    assert locked.json()["error"]["code"] == "LOGIN_TEMPORARILY_LOCKED"


async def test_unknown_and_known_emails_lock_identically(app: Any) -> None:
    async with client_from(app) as setup:
        await register(setup, "real@example.com")
    outcomes: dict[str, list[tuple[int, str]]] = {}
    # Separate client addresses keep the edge rate limiter (per IP) out of the comparison.
    for ip, email in (("192.0.2.10", "real@example.com"), ("192.0.2.11", "ghost2@example.com")):
        async with client_from(app, ip) as client:
            seen = []
            for _ in range(7):
                r = await login(client, email, "wrong-password-123")
                seen.append((r.status_code, r.json()["error"]["code"]))
            outcomes[email] = seen
    assert outcomes["real@example.com"] == outcomes["ghost2@example.com"]
    assert outcomes["real@example.com"][-1] == (429, "LOGIN_TEMPORARILY_LOCKED")


async def test_failures_while_locked_do_not_extend_the_lock(app: Any, services: AppServices) -> None:
    async with client_from(app) as client:
        await register(client, "ext@example.com")
        for _ in range(5):
            await login(client, "ext@example.com", "wrong-password-123")
        for _ in range(3):
            await login(client, "ext@example.com", "wrong-password-123")
    assert await services.cache.get(email_key("ext@example.com")) == "5"


async def test_attacker_cannot_lock_the_real_user_out(app: Any) -> None:
    """The per-client lock only affects the attacker's own address (F-07)."""
    async with client_from(app, "203.0.113.50") as attacker, client_from(app, "198.51.100.7") as owner:
        await register(owner, "victim@example.com")
        for _ in range(5):
            await login(attacker, "victim@example.com", "guess-guess-guess")
        assert (await login(attacker, "victim@example.com")).status_code == 429
        assert (await login(owner, "victim@example.com")).status_code == 200


async def test_distributed_guessing_hits_the_per_email_ceiling(app: Any) -> None:
    async with client_from(app, "198.51.100.1") as owner:
        await register(owner, "spray@example.com")
    for index in range(25):  # 25 = 5 attempts x multiplier 5, each from a new address
        async with client_from(app, f"192.0.2.{index + 1}") as attacker:
            await login(attacker, "spray@example.com", "guess-guess-guess")
    async with client_from(app, "198.51.100.200") as fresh:
        blocked = await login(fresh, "spray@example.com")  # right password, new address
    assert blocked.status_code == 429


async def test_successful_login_resets_the_client_counter(app: Any) -> None:
    async with client_from(app) as client:
        await register(client, "reset@example.com")
        for _ in range(3):
            await login(client, "reset@example.com", "wrong-password-123")
        assert (await login(client, "reset@example.com")).status_code == 200
        for _ in range(4):  # would have been locked without the reset (3 + 4 > 5)
            assert (await login(client, "reset@example.com", "wrong-password-123")).status_code == 401


async def test_failed_logins_do_not_touch_the_shared_audit_chain(
    app: Any, services: AppServices
) -> None:
    audit = services.audit_factory(None)  # type: ignore[arg-type]
    async with client_from(app) as client:
        before = await audit.chain_head(uuid.UUID(int=0))
        for _ in range(3):
            await login(client, "nobody@example.com", "wrong-password-123")
        after = await audit.chain_head(uuid.UUID(int=0))
    assert before == after


async def test_failures_emit_security_events_without_pii(app: Any, services: AppServices) -> None:
    async with client_from(app) as client:
        await login(client, "pii-check@example.com", "wrong-password-123")
    events = services.security_events.events  # type: ignore[attr-defined]
    assert ("login_failed", {"reason": "invalid_credentials"}) in events
    assert "pii-check" not in repr(events) and "wrong-password" not in repr(events)


async def test_login_rehashes_weak_digests(app: Any, services: AppServices) -> None:
    from perichain.domain.identity.value_objects import EmailAddress

    async with client_from(app) as client:
        await register(client, "weak@example.com")
        users = services.user_repository_factory(None)  # type: ignore[arg-type]
        user = await users.get_by_email(EmailAddress("weak@example.com"))
        assert user is not None
        user.hashed_password = HashedPassword(
            PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)
        )
        await users.save(user)
        assert (await login(client, "weak@example.com")).status_code == 200
        refreshed = await users.get_by_email(EmailAddress("weak@example.com"))
    assert refreshed is not None
    assert services.password_hasher.needs_rehash(refreshed.hashed_password) is False


# --- JWT attacks and key rotation (AT-A02) ---------------------------------------------


async def test_access_token_carries_kid_and_round_trips() -> None:
    service = make_token_service()
    token = service.create_access_token(build_user()).token
    assert jwt.get_unverified_header(token)["kid"] == key_id(SECRET)
    claims = await service.decode_access_token(token)
    assert claims.role == "FARMER"


async def test_rotation_previous_secret_still_verifies_until_removed() -> None:
    old = make_token_service(secret=OTHER_SECRET)
    token = old.create_access_token(build_user()).token
    during_rotation = make_token_service(secret=SECRET, previous=(OTHER_SECRET,))
    assert (await during_rotation.decode_access_token(token)).role == "FARMER"
    new_token = during_rotation.create_access_token(build_user()).token
    assert jwt.get_unverified_header(new_token)["kid"] == key_id(SECRET)
    after_rotation = make_token_service(secret=SECRET)
    with pytest.raises(AuthenticationException):
        await after_rotation.decode_access_token(token)


async def test_unknown_kid_is_rejected() -> None:
    service = make_token_service()
    with pytest.raises(AuthenticationException):
        await service.decode_access_token(forge(headers={"kid": "feedfacefeed"}))


async def test_legacy_token_without_kid_is_accepted_if_signed_by_an_active_secret() -> None:
    service = make_token_service(secret=SECRET, previous=(OTHER_SECRET,))
    assert (await service.decode_access_token(forge(secret=OTHER_SECRET))).role == "FARMER"
    with pytest.raises(AuthenticationException):
        await service.decode_access_token(forge(secret="c" * 40))


@pytest.mark.parametrize(
    "token_factory",
    [
        pytest.param(lambda: jwt.encode({"sub": "x"}, key="", algorithm="none"), id="alg-none"),
        pytest.param(lambda: forge(alg="HS384"), id="algorithm-confusion-hs384"),
        pytest.param(lambda: forge({"aud": "someone-else"}), id="wrong-audience"),
        pytest.param(lambda: forge({"iss": "attacker"}), id="wrong-issuer"),
        pytest.param(lambda: forge({"type": "refresh"}), id="refresh-token-as-bearer"),
        pytest.param(lambda: forge(drop=("jti",)), id="missing-jti"),
        pytest.param(lambda: forge(drop=("tenant_id",)), id="missing-tenant"),
        pytest.param(lambda: forge({"sub": "not-a-uuid"}), id="malformed-subject"),
        pytest.param(lambda: forge(secret="z" * 40), id="wrong-signature"),
        pytest.param(lambda: "not.a.jwt", id="garbage"),
    ],
)
async def test_forged_or_malformed_tokens_are_rejected(token_factory: Any) -> None:
    with pytest.raises(AuthenticationException):
        await make_token_service().decode_access_token(token_factory())


async def test_expired_token_is_reported_as_expired() -> None:
    past = int((datetime.now(UTC) - timedelta(minutes=1)).timestamp())
    with pytest.raises(TokenExpiredException):
        await make_token_service().decode_access_token(forge({"exp": past}))


async def test_tampered_payload_is_rejected() -> None:
    service = make_token_service()
    header, payload, signature = service.create_access_token(build_user()).token.split(".")
    flipped = payload[:-2] + ("AA" if payload[-2:] != "AA" else "BB")
    with pytest.raises(AuthenticationException):
        await service.decode_access_token(f"{header}.{flipped}.{signature}")


# --- revocation, rotation, corrupt cache, fail-closed -----------------------------------


async def test_revoke_all_kills_issued_access_tokens_but_not_later_ones() -> None:
    service = make_token_service()
    user = build_user()
    before = service.create_access_token(user).token
    await service.decode_access_token(before)
    await service.revoke_all_for_user(user.tenant_id, user.id)
    with pytest.raises(TokenRevokedException):
        await service.decode_access_token(before)
    await asyncio.sleep(0.01)
    after = service.create_access_token(user).token
    assert (await service.decode_access_token(after)).subject == user.id


async def test_single_token_revocation_by_jti() -> None:
    service = make_token_service()
    token = service.create_access_token(build_user()).token
    claims = await service.decode_access_token(token)
    await service.revoke_access_token(claims.token_id, claims.expires_at)
    with pytest.raises(TokenRevokedException):
        await service.decode_access_token(token)


async def test_concurrent_refresh_has_exactly_one_winner() -> None:
    service = make_token_service()
    raw = await service.issue_refresh_token(build_user())
    results = await asyncio.gather(
        service.rotate_refresh_token(raw), service.rotate_refresh_token(raw), return_exceptions=True
    )
    assert sum(not isinstance(r, Exception) for r in results) == 1


async def test_replay_of_a_rotated_refresh_token_revokes_the_session() -> None:
    service = make_token_service()
    user = build_user()
    raw = await service.issue_refresh_token(user)
    access = service.create_access_token(user).token
    await service.rotate_refresh_token(raw)
    with pytest.raises(TokenRevokedException):
        await service.rotate_refresh_token(raw)
    with pytest.raises(TokenRevokedException):
        await service.decode_access_token(access)


@pytest.mark.parametrize("stored", ["{not json", '["list"]', '{"tenant_id":"x","user_id":"y"}', "{}"])
async def test_corrupt_refresh_cache_entries_are_a_401_not_a_crash(stored: str) -> None:
    cache = InMemoryCache()
    service = make_token_service(cache)
    raw = "some-refresh-token"
    digest = hashlib.sha256(raw.encode()).hexdigest()
    await cache.set(f"auth:refresh:{digest}", stored, 60)
    with pytest.raises(InvalidCredentialsException):
        await service.rotate_refresh_token(raw)


class SwitchableCache(InMemoryCache):
    """Behaves normally until ``down`` is set, then every call fails like a dead Redis."""

    down = False

    async def get(self, key: str) -> str | None:
        if self.down:
            raise ConnectionError("redis down")
        return await super().get(key)

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        if self.down:
            raise ConnectionError("redis down")
        await super().set(key, value, ttl_seconds)

    async def incr_with_ttl(self, key: str, ttl_seconds: int) -> int:
        if self.down:
            raise ConnectionError("redis down")
        return await super().incr_with_ttl(key, ttl_seconds)


async def test_token_decode_fails_closed_when_the_revocation_store_is_down() -> None:
    cache = SwitchableCache()
    service = make_token_service(cache)
    token = service.create_access_token(build_user()).token
    cache.down = True
    with pytest.raises(AuthBackendUnavailableException):
        await service.decode_access_token(token)


async def test_http_requests_fail_closed_with_503_when_the_session_store_is_down(
    services: AppServices,
) -> None:
    cache = SwitchableCache()
    wired = dataclasses.replace(services, cache=cache, token_service=make_token_service(cache))
    app = create_app(services=wired)
    async with client_from(app) as client:
        await register(client, "closed@example.com")
        await approve_user(services, "closed@example.com")
        tokens = (await login(client, "closed@example.com")).json()
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}
        assert (await client.get(f"{PREFIX}/me", headers=headers)).status_code == 200
        cache.down = True
        me = await client.get(f"{PREFIX}/me", headers=headers)
        attempt = await login(client, "closed@example.com")
    assert me.status_code == 503 and me.json()["error"]["code"] == "AUTH_BACKEND_UNAVAILABLE"
    assert attempt.status_code == 503  # lockout counters unreadable: refuse, don't skip


async def test_logout_all_ends_every_session_immediately(app: Any) -> None:
    async with client_from(app) as client:
        await register(client, "multi@example.com")
        first = (await login(client, "multi@example.com")).json()
        second = (await login(client, "multi@example.com")).json()
        auth_first = {"Authorization": f"Bearer {first['access_token']}"}
        auth_second = {"Authorization": f"Bearer {second['access_token']}"}
        assert (await client.post(f"{PREFIX}/logout-all", headers=auth_first)).status_code == 204
        for headers in (auth_first, auth_second):
            denied = await client.get(f"{PREFIX}/me", headers=headers)
            assert denied.status_code == 401 and denied.json()["error"]["code"] == "TOKEN_REVOKED"
        for tokens in (first, second):
            refresh = await client.post(
                f"{PREFIX}/refresh", json={"refresh_token": tokens["refresh_token"]}
            )
            assert refresh.status_code == 401
        assert (await login(client, "multi@example.com")).status_code == 200  # can sign in again


async def test_suspended_tenant_cannot_log_in_or_refresh(app: Any, services: AppServices) -> None:
    async with client_from(app) as client:
        await register(client, "susp@example.com")
        tokens = (await login(client, "susp@example.com")).json()
        tenants = services.tenant_repository_factory(None)  # type: ignore[arg-type]
        tenant = await tenants.get_by_id(uuid.UUID(tokens["user"]["tenant_id"]))
        assert tenant is not None
        tenant.suspend()
        await tenants.save(tenant)

        denied_login = await login(client, "susp@example.com")
        refresh = await client.post(
            f"{PREFIX}/refresh", json={"refresh_token": tokens["refresh_token"]}
        )
        old_access = await client.get(
            f"{PREFIX}/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
        )
    assert denied_login.status_code == 401
    assert denied_login.json()["error"]["code"] == "INVALID_CREDENTIALS"
    assert refresh.status_code == 403
    assert old_access.status_code == 401  # the refresh attempt withdrew every session
