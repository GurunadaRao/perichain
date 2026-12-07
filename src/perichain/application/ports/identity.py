from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from perichain.domain.common.events import AuditEvent
from perichain.domain.identity.models import User
from perichain.domain.identity.otp import OTPChallenge, OTPChannel
from perichain.domain.identity.value_objects import HashedPassword

# ---------------------------------------------------------------------------
# Value payloads crossing the application boundary (framework-free)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AccessTokenClaims:
    subject: uuid.UUID
    tenant_id: uuid.UUID
    role: str
    token_id: str
    expires_at: datetime
    token_type: str = "access"
    # Permission snapshot from token issuance. Empty for legacy tokens; the RBAC
    # dependency falls back to a deny-by-default role lookup in that case.
    permissions: tuple[str, ...] = ()
    # "onboarding" for users awaiting approval (restricted routes), else "full".
    scope: str = "full"


@dataclass(frozen=True, slots=True)
class RefreshContext:
    """Result of validating a refresh token; contains no credential material."""

    subject: uuid.UUID
    tenant_id: uuid.UUID
    token_id: str


@dataclass(frozen=True, slots=True)
class AccessToken:
    token: str
    expires_in_seconds: int


@dataclass(frozen=True, slots=True)
class TokenPair:
    access_token: str
    refresh_token: str
    access_token_expires_in_seconds: int
    token_type: str = "Bearer"


@dataclass(frozen=True, slots=True)
class OTPDelivery:
    """Issued code material. ``dev_code`` is populated only by the development adapter."""

    hashed_code: str
    expires_at: datetime
    provider_reference: str | None = None
    dev_code: str | None = None


# ---------------------------------------------------------------------------
# Ports — stable seams. Adapters implement these; use cases depend only on them.
# ---------------------------------------------------------------------------


class IPasswordHasher(Protocol):
    """One-way password hashing (Argon2id in production)."""

    def hash(self, raw_password: str) -> HashedPassword: ...

    def verify(self, raw_password: str, hashed_password: HashedPassword) -> bool: ...

    async def ahash(self, raw_password: str) -> HashedPassword:
        """Hash off the event loop with bounded concurrency (CPU/memory hard)."""
        ...

    async def averify(self, raw_password: str, hashed_password: HashedPassword) -> bool:
        """Verify off the event loop with bounded concurrency."""
        ...

    def needs_rehash(self, hashed_password: HashedPassword) -> bool:
        """True when the stored digest uses weaker parameters than current policy."""
        ...

    @property
    def dummy_hash(self) -> HashedPassword:
        """A valid digest of a random secret, verified when the account does not exist
        so unknown and known emails cost the same CPU time."""
        ...


class ISecurityEvents(Protocol):
    """Sink for security telemetry (failed logins, lockouts, denials).

    Deliberately separate from the business audit chain: unauthenticated events are
    attacker-controlled in volume and must not write to a shared, row-locked ledger.
    Never pass emails, passwords, tokens or OTP codes.
    """

    def record(self, event: str, **fields: str | int | bool) -> None: ...


class ICacheService(Protocol):
    """Minimal, reusable cache abstraction (Redis in production, memory in tests)."""

    async def get(self, key: str) -> str | None: ...

    async def set(self, key: str, value: str, ttl_seconds: int) -> None: ...

    async def delete(self, key: str) -> None: ...

    async def consume(self, key: str) -> str | None:
        """Atomically returns and removes a value (single-use secret rotation)."""
        ...

    async def add_if_absent(self, key: str, value: str, ttl_seconds: int) -> bool: ...

    async def incr_with_ttl(self, key: str, ttl_seconds: int) -> int:
        """Atomically increments a counter, seeding its TTL only on first creation."""
        ...

    async def ping(self) -> bool:
        """Liveness probe for readiness checks; never raises for dependency errors."""
        ...


class ITokenService(Protocol):
    """JWT access tokens plus hashed, rotating, revocable refresh tokens."""

    def create_access_token(self, user: User) -> AccessToken:
        """Creates an access token only; refresh token is issued separately."""
        ...

    async def decode_access_token(self, token: str) -> AccessTokenClaims:
        """Verifies signature/claims and confirms the token has not been revoked."""
        ...

    async def issue_refresh_token(self, user: User) -> str:
        """Returns the raw refresh token exactly once; stores only its digest."""
        ...

    async def rotate_refresh_token(self, raw_token: str) -> RefreshContext:
        """Atomically validates and consumes a refresh token (rotation on use)."""
        ...

    async def revoke_refresh_token(self, raw_token: str) -> None: ...

    async def revoke_all_for_user(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> None: ...

    async def revoke_access_token(self, token_id: str, expires_at: datetime) -> None: ...


class IOTPVerificationService(Protocol):
    """Issues, hashes, delivers and verifies one-time codes."""

    async def issue_code(
        self,
        *,
        challenge_id: uuid.UUID,
        destination: str,
        channel: OTPChannel,
        code_length: int,
        ttl_seconds: int,
    ) -> OTPDelivery: ...

    def verify(self, hashed_code: str, provided_code: str) -> bool: ...

    async def deliver(
        self, *, challenge_id: uuid.UUID, destination: str, channel: OTPChannel
    ) -> None: ...


class IOTPChallengeStore(Protocol):
    """Persistence seam for OTP challenge state (TTL-backed cache)."""

    async def save(self, challenge: OTPChallenge) -> None: ...

    async def get(self, challenge_id: uuid.UUID) -> OTPChallenge | None: ...

    async def try_consume(self, challenge_id: uuid.UUID) -> OTPChallenge | None:
        """Atomically claims a challenge so concurrent verifications cannot both win."""
        ...

    async def delete(self, challenge_id: uuid.UUID) -> None: ...


class IAuditSink(Protocol):
    """Append-only audit ledger writer with hash-chain support."""

    async def chain_head(self, tenant_id: uuid.UUID) -> tuple[int, str]:
        """Returns the locked (sequence, hash) head of a tenant's audit chain."""
        ...

    async def last_hash(self, tenant_id: uuid.UUID) -> str: ...

    async def append(self, event: AuditEvent) -> None: ...
