from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt

from perichain.application.ports.identity import (
    AccessToken,
    AccessTokenClaims,
    ICacheService,
    ITokenService,
    RefreshContext,
)
from perichain.domain.common.exceptions import (
    AuthenticationException,
    InvalidCredentialsException,
    TokenExpiredException,
    TokenRevokedException,
)
from perichain.domain.identity.models import User
from perichain.domain.identity.permissions import permissions_for_role


@dataclass(frozen=True, slots=True)
class TokenServiceConfig:
    secret: str
    algorithm: str
    issuer: str
    audience: str
    access_token_expire_minutes: int
    refresh_token_expire_days: int


class JwtTokenService(ITokenService):
    """Stateless access tokens + hashed, rotating, revocable refresh tokens.

    Refresh tokens are opaque random values; only SHA-256 digests are stored in the
    cache. Rotation consumes the previous token, and replay triggers family revocation.
    """

    def __init__(self, *, config: TokenServiceConfig, cache: ICacheService) -> None:
        self._config = config
        self._cache = cache

    # -- access tokens -------------------------------------------------------

    def create_access_token(self, user: User) -> AccessToken:
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(minutes=self._config.access_token_expire_minutes)
        payload: dict[str, Any] = {
            "sub": str(user.id),
            "tenant_id": str(user.tenant_id),
            "role": user.role.value,
            "permissions": sorted(permission.value for permission in permissions_for_role(user.role)),
            "type": "access",
            "jti": uuid.uuid4().hex,
            "iat": int(now.timestamp()),
            "exp": int(expires_at.timestamp()),
            "iss": self._config.issuer,
            "aud": self._config.audience,
        }
        token = jwt.encode(payload, self._config.secret, algorithm=self._config.algorithm)
        return AccessToken(token=token, expires_in_seconds=self._config.access_token_expire_minutes * 60)

    async def decode_access_token(self, token: str) -> AccessTokenClaims:
        try:
            payload = jwt.decode(
                token,
                self._config.secret,
                algorithms=[self._config.algorithm],
                audience=self._config.audience,
                issuer=self._config.issuer,
                options={"require": ["exp", "iat", "sub", "jti", "tenant_id"]},
            )
        except jwt.ExpiredSignatureError:
            raise TokenExpiredException() from None
        except jwt.InvalidTokenError:
            raise AuthenticationException() from None

        if payload.get("type") != "access":
            raise AuthenticationException()
        if await self.is_access_token_revoked(str(payload["jti"])):
            raise TokenRevokedException()

        try:
            return AccessTokenClaims(
                subject=uuid.UUID(str(payload["sub"])),
                tenant_id=uuid.UUID(str(payload["tenant_id"])),
                role=str(payload.get("role", "")),
                token_id=str(payload["jti"]),
                expires_at=datetime.fromtimestamp(int(payload["exp"]), tz=timezone.utc),
                permissions=tuple(
                    value for value in payload.get("permissions", []) if isinstance(value, str)
                ),
            )
        except (ValueError, TypeError, KeyError):
            raise AuthenticationException() from None

    async def revoke_access_token(self, token_id: str, expires_at: datetime) -> None:
        remaining = int((expires_at - datetime.now(timezone.utc)).total_seconds())
        if remaining > 0:
            await self._cache.set(f"auth:revoked-access:{token_id}", "1", remaining)

    async def is_access_token_revoked(self, token_id: str) -> bool:
        return await self._cache.get(f"auth:revoked-access:{token_id}") is not None

    # -- refresh tokens ------------------------------------------------------

    def _refresh_key(self, digest: str) -> str:
        return f"auth:refresh:{digest}"

    @staticmethod
    def _digest(raw_token: str) -> str:
        return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    def _family_key(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> str:
        return f"auth:refresh-family:{tenant_id}:{user_id}"

    @property
    def _refresh_ttl(self) -> int:
        return self._config.refresh_token_expire_days * 86400

    @staticmethod
    def _decode_json(raw: str | None) -> dict[str, Any] | None:
        if raw is None:
            return None
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None

    async def _read_json(self, key: str) -> dict[str, Any] | None:
        return self._decode_json(await self._cache.get(key))

    async def _write_json(self, key: str, value: dict[str, Any], ttl: int) -> None:
        await self._cache.set(key, json.dumps(value, separators=(",", ":")), ttl)

    async def issue_refresh_token(self, user: User) -> str:
        raw = secrets.token_urlsafe(48)
        digest = self._digest(raw)
        await self._write_json(
            self._refresh_key(digest),
            {"tenant_id": str(user.tenant_id), "user_id": str(user.id), "jti": uuid.uuid4().hex},
            self._refresh_ttl,
        )
        family_key = self._family_key(user.tenant_id, user.id)
        family = await self._read_json(family_key) or {"digests": []}
        digests: list[str] = family.get("digests", [])
        digests.append(digest)
        family["digests"] = digests
        await self._write_json(family_key, family, self._refresh_ttl)
        return raw

    async def rotate_refresh_token(self, raw_token: str) -> RefreshContext:
        digest = self._digest(raw_token)
        # Atomic GETDEL prevents two concurrent refreshes from both consuming the
        # same token. A second caller sees the replay tombstone below and is denied.
        payload = self._decode_json(await self._cache.consume(self._refresh_key(digest)))
        if payload is None:
            # Replay of an already-consumed token: revoke every token in the family.
            tombstone = await self._read_json(f"auth:refresh-used:{digest}")
            if tombstone is not None:
                await self.revoke_all_for_user(
                    uuid.UUID(tombstone["tenant_id"]), uuid.UUID(tombstone["user_id"])
                )
                raise TokenRevokedException()
            raise InvalidCredentialsException()

        tenant_id = uuid.UUID(payload["tenant_id"])
        user_id = uuid.UUID(payload["user_id"])
        await self._write_json(
            f"auth:refresh-used:{digest}",
            {"tenant_id": str(tenant_id), "user_id": str(user_id)},
            self._refresh_ttl,
        )
        family_key = self._family_key(tenant_id, user_id)
        family = await self._read_json(family_key) or {"digests": []}
        family["digests"] = [d for d in family.get("digests", []) if d != digest]
        await self._write_json(family_key, family, self._refresh_ttl)
        return RefreshContext(subject=user_id, tenant_id=tenant_id, token_id=str(payload.get("jti", "")))

    async def revoke_refresh_token(self, raw_token: str) -> None:
        digest = self._digest(raw_token)
        payload = await self._read_json(self._refresh_key(digest))
        if payload is None:
            return
        tenant_id = uuid.UUID(payload["tenant_id"])
        user_id = uuid.UUID(payload["user_id"])
        await self._cache.delete(self._refresh_key(digest))
        family_key = self._family_key(tenant_id, user_id)
        family = await self._read_json(family_key) or {"digests": []}
        family["digests"] = [d for d in family.get("digests", []) if d != digest]
        await self._write_json(family_key, family, self._refresh_ttl)

    async def revoke_all_for_user(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> None:
        family_key = self._family_key(tenant_id, user_id)
        family = await self._read_json(family_key) or {"digests": []}
        for digest in family.get("digests", []):
            await self._cache.delete(self._refresh_key(digest))
        await self._cache.delete(family_key)
