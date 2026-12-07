from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

import jwt

from perichain.application.ports.identity import (
    AccessToken,
    AccessTokenClaims,
    ICacheService,
    ITokenService,
    RefreshContext,
)
from perichain.domain.common.exceptions import (
    AuthBackendUnavailableException,
    AuthenticationException,
    DomainException,
    InvalidCredentialsException,
    TokenExpiredException,
    TokenRevokedException,
)
from perichain.domain.identity.models import User, UserStatus
from perichain.domain.identity.permissions import ONBOARDING_PERMISSIONS, permissions_for_role

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class TokenServiceConfig:
    secret: str
    algorithm: str
    issuer: str
    audience: str
    access_token_expire_minutes: int
    refresh_token_expire_days: int
    # Earlier signing secrets still accepted for verification (rotation window, ADR-0005).
    previous_secrets: tuple[str, ...] = ()


def key_id(secret: str) -> str:
    """Stable, non-reversible identifier of a signing secret (JWT ``kid`` header)."""
    return hashlib.sha256(b"perichain-kid:" + secret.encode("utf-8")).hexdigest()[:12]


class JwtTokenService(ITokenService):
    """HS256 access tokens + hashed, rotating, revocable refresh tokens.

    Access tokens carry a ``kid`` so the signing secret can be rotated without logging
    anyone out: the new secret signs, the previous one still verifies until its tokens
    expire. Revocation is checked on every request and **fails closed**: if the
    revocation store is unreachable the request is refused (503), never waved through.

    Refresh tokens are opaque random values; only SHA-256 digests are stored in the
    cache. Rotation consumes the previous token, and replay triggers family revocation.
    """

    def __init__(self, *, config: TokenServiceConfig, cache: ICacheService) -> None:
        self._config = config
        self._cache = cache
        self._kid = key_id(config.secret)
        self._keyring = {key_id(s): s for s in (config.secret, *config.previous_secrets)}

    # -- helpers -------------------------------------------------------------

    @staticmethod
    async def _guarded(operation: Awaitable[T]) -> T:
        """Maps any store failure to a fail-closed 503; domain errors pass through."""
        try:
            return await operation
        except DomainException:
            raise
        except Exception:
            raise AuthBackendUnavailableException() from None

    @staticmethod
    def _ids(payload: dict[str, Any] | None) -> tuple[uuid.UUID, uuid.UUID] | None:
        """Typed parse of cached identity fields; corrupt data is 'absent', not a 500."""
        if not payload:
            return None
        try:
            return uuid.UUID(str(payload["tenant_id"])), uuid.UUID(str(payload["user_id"]))
        except (KeyError, ValueError, TypeError):
            return None

    @property
    def _revocation_ttl(self) -> int:
        return self._config.access_token_expire_minutes * 60 + 60

    @staticmethod
    def _revoked_before_key(tenant_id: uuid.UUID, user_id: uuid.UUID) -> str:
        return f"auth:user-revoked-before:{tenant_id}:{user_id}"

    def _verification_keys(self, token: str) -> list[str]:
        try:
            kid = jwt.get_unverified_header(token).get("kid")
        except jwt.InvalidTokenError:
            raise AuthenticationException() from None
        if kid is None:  # issued before key IDs existed: try every active secret
            return list(self._keyring.values())
        secret = self._keyring.get(str(kid))
        if secret is None:
            raise AuthenticationException()
        return [secret]

    # -- access tokens -------------------------------------------------------

    def create_access_token(self, user: User) -> AccessToken:
        now = datetime.now(UTC)
        expires_at = now + timedelta(minutes=self._config.access_token_expire_minutes)
        # Awaiting approval: a token that can only verify contacts and finish onboarding.
        onboarding = user.status == UserStatus.PENDING_VERIFICATION
        permissions = ONBOARDING_PERMISSIONS if onboarding else permissions_for_role(user.role)
        payload: dict[str, Any] = {
            "sub": str(user.id),
            "tenant_id": str(user.tenant_id),
            "role": user.role.value,
            "scope": "onboarding" if onboarding else "full",
            "permissions": sorted(permission.value for permission in permissions),
            "type": "access",
            "jti": uuid.uuid4().hex,
            "iat": int(now.timestamp()),
            # Millisecond issue time: lets "revoke everything issued before X" be exact.
            "iat_ms": int(now.timestamp() * 1000),
            "exp": int(expires_at.timestamp()),
            "iss": self._config.issuer,
            "aud": self._config.audience,
        }
        token = jwt.encode(
            payload,
            self._config.secret,
            algorithm=self._config.algorithm,
            headers={"kid": self._kid},
        )
        return AccessToken(token=token, expires_in_seconds=self._config.access_token_expire_minutes * 60)

    async def decode_access_token(self, token: str) -> AccessTokenClaims:
        payload: dict[str, Any] | None = None
        for secret in self._verification_keys(token):
            try:
                payload = jwt.decode(
                    token,
                    secret,
                    algorithms=[self._config.algorithm],
                    audience=self._config.audience,
                    issuer=self._config.issuer,
                    options={"require": ["exp", "iat", "sub", "jti", "tenant_id"]},
                )
                break
            except jwt.ExpiredSignatureError:
                raise TokenExpiredException() from None
            except jwt.InvalidSignatureError:
                continue  # maybe signed with another active secret
            except jwt.InvalidTokenError:
                raise AuthenticationException() from None
        if payload is None:
            raise AuthenticationException()

        if payload.get("type") != "access":
            raise AuthenticationException()

        try:
            subject = uuid.UUID(str(payload["sub"]))
            tenant_id = uuid.UUID(str(payload["tenant_id"]))
            issued_ms = int(payload.get("iat_ms", int(payload["iat"]) * 1000))
            claims = AccessTokenClaims(
                subject=subject,
                tenant_id=tenant_id,
                role=str(payload.get("role", "")),
                token_id=str(payload["jti"]),
                expires_at=datetime.fromtimestamp(int(payload["exp"]), tz=UTC),
                permissions=tuple(
                    value for value in payload.get("permissions", []) if isinstance(value, str)
                ),
                scope="onboarding" if payload.get("scope") == "onboarding" else "full",
            )
        except (ValueError, TypeError, KeyError):
            raise AuthenticationException() from None

        await self._guarded(self._ensure_not_revoked(claims, issued_ms))
        return claims

    async def _ensure_not_revoked(self, claims: AccessTokenClaims, issued_ms: int) -> None:
        if await self.is_access_token_revoked(claims.token_id):
            raise TokenRevokedException()
        marker = await self._cache.get(self._revoked_before_key(claims.tenant_id, claims.subject))
        if marker is not None:
            try:
                revoked_ms = int(marker)
            except ValueError:
                revoked_ms = 2**62  # unreadable marker: treat as "revoked", never as "valid"
            if issued_ms <= revoked_ms:
                raise TokenRevokedException()

    async def revoke_access_token(self, token_id: str, expires_at: datetime) -> None:
        remaining = int((expires_at - datetime.now(UTC)).total_seconds())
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
        return await self._guarded(self._issue_refresh_token(user))

    async def _issue_refresh_token(self, user: User) -> str:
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
        return await self._guarded(self._rotate_refresh_token(raw_token))

    async def _rotate_refresh_token(self, raw_token: str) -> RefreshContext:
        digest = self._digest(raw_token)
        # Atomic GETDEL prevents two concurrent refreshes from both consuming the
        # same token. A second caller sees the replay tombstone below and is denied.
        payload = self._decode_json(await self._cache.consume(self._refresh_key(digest)))
        if payload is None:
            # Replay of an already-consumed token: revoke every token in the family.
            replayed = self._ids(await self._read_json(f"auth:refresh-used:{digest}"))
            if replayed is not None:
                await self.revoke_all_for_user(*replayed)
                raise TokenRevokedException()
            raise InvalidCredentialsException()

        ids = self._ids(payload)
        if ids is None:  # corrupt cache entry: refuse, never crash
            raise InvalidCredentialsException()
        tenant_id, user_id = ids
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
        await self._guarded(self._revoke_refresh_token(raw_token))

    async def _revoke_refresh_token(self, raw_token: str) -> None:
        digest = self._digest(raw_token)
        ids = self._ids(await self._read_json(self._refresh_key(digest)))
        if ids is None:
            return
        tenant_id, user_id = ids
        await self._cache.delete(self._refresh_key(digest))
        family_key = self._family_key(tenant_id, user_id)
        family = await self._read_json(family_key) or {"digests": []}
        family["digests"] = [d for d in family.get("digests", []) if d != digest]
        await self._write_json(family_key, family, self._refresh_ttl)

    async def revoke_all_for_user(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> None:
        """Kills every refresh token AND every access token already issued to the user."""
        await self._guarded(self._revoke_all_for_user(tenant_id, user_id))

    async def _revoke_all_for_user(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> None:
        # Marker first: even if the refresh cleanup below fails midway, access tokens
        # issued before this instant are already dead.
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        await self._cache.set(
            self._revoked_before_key(tenant_id, user_id), str(now_ms), self._revocation_ttl
        )
        family_key = self._family_key(tenant_id, user_id)
        family = await self._read_json(family_key) or {"digests": []}
        for digest in family.get("digests", []):
            await self._cache.delete(self._refresh_key(digest))
        await self._cache.delete(family_key)
