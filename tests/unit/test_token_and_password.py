from __future__ import annotations

import hashlib

import jwt
import pytest

from perichain.application.ports.identity import AccessTokenClaims
from perichain.domain.common.exceptions import AuthenticationException, TokenRevokedException
from perichain.domain.identity.models import UserStatus
from perichain.infrastructure.bootstrap import AppServices
from perichain.infrastructure.security.password_hasher import Argon2idPasswordHasher
from tests.helpers import build_user


def test_argon2id_hash_never_stores_plaintext() -> None:
    hasher = Argon2idPasswordHasher()
    digest = hasher.hash("CorrectHorseBatteryStaple!42")
    assert "CorrectHorse" not in digest.value
    assert digest.value.startswith("$argon2id$")
    assert hasher.verify("CorrectHorseBatteryStaple!42", digest)
    assert not hasher.verify("wrong-password", digest)
    assert hasher.hash("CorrectHorseBatteryStaple!42").value != digest.value


@pytest.mark.asyncio
async def test_access_token_round_trip_and_revocation(services: AppServices) -> None:
    user = build_user(status=UserStatus.ACTIVE)
    tokens = services.token_service
    issued = tokens.create_access_token(user)
    claims = await tokens.decode_access_token(issued.token)

    assert isinstance(claims, AccessTokenClaims)
    assert claims.scope == "full"
    assert claims.subject == user.id
    assert claims.tenant_id == user.tenant_id
    assert claims.role == user.role.value
    assert "CONTRACTS_WRITE" in claims.permissions
    assert "TENANTS_READ" not in claims.permissions
    assert issued.expires_in_seconds <= 15 * 60

    forged = jwt.encode({"sub": str(user.id)}, "attacker-secret", algorithm="HS256")
    with pytest.raises(AuthenticationException):
        await tokens.decode_access_token(forged)

    await tokens.revoke_access_token(claims.token_id, claims.expires_at)
    with pytest.raises(TokenRevokedException):
        await tokens.decode_access_token(issued.token)


@pytest.mark.asyncio
async def test_refresh_rotation_stores_only_digest_and_detects_replay(services: AppServices) -> None:
    user = build_user()
    tokens = services.token_service
    raw = await tokens.issue_refresh_token(user)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()

    assert await services.cache.get(f"auth:refresh:{digest}") is not None
    assert await services.cache.get(raw) is None

    context = await tokens.rotate_refresh_token(raw)
    assert context.subject == user.id
    assert context.tenant_id == user.tenant_id
    assert await services.cache.get(f"auth:refresh:{digest}") is None

    # Replay of a consumed token must revoke the whole family.
    with pytest.raises(TokenRevokedException):
        await tokens.rotate_refresh_token(raw)
