from __future__ import annotations

import hashlib
import uuid

from perichain.application.common.pagination import PaginatedList
from perichain.application.identity.audit import record_audit_event
from perichain.application.identity.dto import (
    AuthenticationResult,
    TenantList,
    UserProfile,
)
from perichain.application.identity.mappers import to_tenant_summary, to_user_profile
from perichain.application.identity.policy import IdentityPolicy
from perichain.application.ports.identity import (
    AccessTokenClaims,
    IAuditSink,
    ICacheService,
    IPasswordHasher,
    ISecurityEvents,
    ITokenService,
    TokenPair,
)
from perichain.application.ports.repositories import ITenantReader, IUserRepository
from perichain.domain.common.events import AuditAction
from perichain.domain.common.exceptions import (
    AccountSuspendedException,
    AuthBackendUnavailableException,
    DomainException,
    EntityNotFoundException,
    InvalidCredentialsException,
    InvariantViolationException,
    LoginLockedException,
)
from perichain.domain.identity.models import TenantStatus
from perichain.domain.identity.value_objects import EmailAddress

SYSTEM_TENANT_ID = uuid.UUID(int=0)

# A corrupt/non-numeric counter must read as "locked", never as "zero attempts".
_UNREADABLE_COUNTER = 2**31


def _count(raw: str | None) -> int:
    if raw is None:
        return 0
    try:
        return int(raw)
    except ValueError:
        return _UNREADABLE_COUNTER


def login_lock_keys(email: EmailAddress, client_ip: str) -> tuple[str, str]:
    """(per client and email, per email) failure counters."""
    email_hash = hashlib.sha256(str(email).lower().encode("utf-8")).hexdigest()[:32]
    return f"auth:login:pair:{email_hash}:{client_ip}", f"auth:login:email:{email_hash}"


class AuthenticateUserUseCase:
    """Verifies credentials and issues a short-lived access / rotating refresh pair.

    Security properties (M2):
    * **Lockout lives in Redis** (atomic counters), not in the request's DB transaction,
      so a failed login can no longer be rolled back along with the HTTP error (F-01).
    * Counters are keyed on a hash of the email whether or not the account exists, so a
      lock never reveals existence. Two scopes: per (client, email) stops a single
      attacker (who only locks themselves out), and a higher per-email ceiling stops
      distributed guessing (F-07).
    * A locked request is refused **before** any password hashing, and failures while
      locked are not counted, so the lock is never extended.
    * Exactly one Argon2 verification runs for known and unknown emails (dummy digest),
      off the event loop (F-04, F-05).
    * Failures go to security telemetry, not the shared audit chain (F-06).
    """

    def __init__(
        self,
        *,
        users: IUserRepository,
        tenants: ITenantReader,
        hasher: IPasswordHasher,
        tokens: ITokenService,
        audit: IAuditSink,
        policy: IdentityPolicy,
        cache: ICacheService,
        security_events: ISecurityEvents,
    ) -> None:
        self._users = users
        self._tenants = tenants
        self._hasher = hasher
        self._tokens = tokens
        self._audit = audit
        self._policy = policy
        self._cache = cache
        self._events = security_events

    async def execute(
        self, *, email: str, password: str, client_ip: str = "unknown"
    ) -> AuthenticationResult:
        email_vo = EmailAddress(email)
        pair_key, email_key = login_lock_keys(email_vo, client_ip)
        window = self._policy.login_lock_minutes * 60

        await self._refuse_if_locked(pair_key, email_key)

        user = await self._users.get_by_email(email_vo)
        reference = user.hashed_password if user is not None else self._hasher.dummy_hash
        password_ok = await self._hasher.averify(password, reference)

        if user is None or not password_ok:
            await self._count_failure(pair_key, email_key, window)
            self._events.record("login_failed", reason="invalid_credentials")
            raise InvalidCredentialsException()

        tenant = await self._tenants.get_by_id(user.tenant_id)
        if tenant is None or tenant.status == TenantStatus.SUSPENDED:
            self._events.record("login_denied", reason="tenant_inactive")
            raise InvalidCredentialsException()

        try:
            user.ensure_can_authenticate()
        except DomainException:
            self._events.record("login_denied", reason="account_state")
            raise InvalidCredentialsException() from None

        if self._hasher.needs_rehash(user.hashed_password):
            user.hashed_password = await self._hasher.ahash(password)

        access = self._tokens.create_access_token(user)
        refresh_token = await self._tokens.issue_refresh_token(user)
        user.record_successful_login()
        await self._users.save(user)
        await self._clear(pair_key)

        await record_audit_event(
            self._audit,
            tenant_id=user.tenant_id,
            actor_user_id=user.id,
            action=AuditAction.USER_LOGGED_IN,
            entity_type="User",
            entity_id=user.id,
        )
        self._events.record("login_succeeded")

        return AuthenticationResult(
            tokens=TokenPair(
                access_token=access.token,
                refresh_token=refresh_token,
                access_token_expires_in_seconds=access.expires_in_seconds,
            ),
            user=to_user_profile(user),
        )

    # -- lockout (Redis, fail closed) ----------------------------------------

    async def _refuse_if_locked(self, pair_key: str, email_key: str) -> None:
        try:
            pair = _count(await self._cache.get(pair_key))
            total = _count(await self._cache.get(email_key))
        except Exception:
            raise AuthBackendUnavailableException() from None
        pair_limit = self._policy.login_max_attempts
        total_limit = pair_limit * self._policy.login_global_multiplier
        if pair >= pair_limit or total >= total_limit:
            self._events.record("login_locked")
            raise LoginLockedException()

    async def _count_failure(self, pair_key: str, email_key: str, window: int) -> None:
        try:
            await self._cache.incr_with_ttl(pair_key, window)
            await self._cache.incr_with_ttl(email_key, window)
        except Exception:
            raise AuthBackendUnavailableException() from None

    async def _clear(self, pair_key: str) -> None:
        try:
            await self._cache.delete(pair_key)
        except Exception:
            # Best effort: a stale counter only makes the next attempt stricter.
            self._events.record("login_counter_clear_failed")


class RefreshAccessTokenUseCase:
    """Rotates a refresh token and issues a fresh access token."""

    def __init__(
        self,
        *,
        users: IUserRepository,
        tenants: ITenantReader,
        tokens: ITokenService,
        audit: IAuditSink,
    ) -> None:
        self._users = users
        self._tenants = tenants
        self._tokens = tokens
        self._audit = audit

    async def execute(self, *, refresh_token: str) -> AuthenticationResult:
        context = await self._tokens.rotate_refresh_token(refresh_token)
        user = await self._users.get_by_id(context.tenant_id, context.subject)
        if user is None:
            await self._tokens.revoke_all_for_user(context.tenant_id, context.subject)
            raise InvalidCredentialsException()

        tenant = await self._tenants.get_by_id(user.tenant_id)
        try:
            user.ensure_can_authenticate()
            if tenant is None or tenant.status == TenantStatus.SUSPENDED:
                raise AccountSuspendedException()
        except DomainException:
            # Authority was withdrawn since login: kill every session, not just this one.
            await self._tokens.revoke_all_for_user(user.tenant_id, user.id)
            raise

        access = self._tokens.create_access_token(user)
        new_refresh = await self._tokens.issue_refresh_token(user)
        await record_audit_event(
            self._audit,
            tenant_id=user.tenant_id,
            actor_user_id=user.id,
            action=AuditAction.TOKEN_REFRESHED,
            entity_type="User",
            entity_id=user.id,
        )
        return AuthenticationResult(
            tokens=TokenPair(
                access_token=access.token,
                refresh_token=new_refresh,
                access_token_expires_in_seconds=access.expires_in_seconds,
            ),
            user=to_user_profile(user),
        )


class LogoutUseCase:
    """Revokes both the refresh token and the presented access token (jti blacklist)."""

    def __init__(self, *, tokens: ITokenService, audit: IAuditSink) -> None:
        self._tokens = tokens
        self._audit = audit

    async def execute(self, *, refresh_token: str | None, claims: AccessTokenClaims) -> None:
        if refresh_token:
            await self._tokens.revoke_refresh_token(refresh_token)
        await self._tokens.revoke_access_token(claims.token_id, claims.expires_at)
        await record_audit_event(
            self._audit,
            tenant_id=claims.tenant_id,
            actor_user_id=claims.subject,
            action=AuditAction.TOKEN_REVOKED,
            entity_type="User",
            entity_id=claims.subject,
        )


class LogoutAllUseCase:
    """Ends every session of the caller: all refresh tokens and all access tokens
    issued so far die immediately (F-08)."""

    def __init__(self, *, tokens: ITokenService, audit: IAuditSink) -> None:
        self._tokens = tokens
        self._audit = audit

    async def execute(self, *, claims: AccessTokenClaims) -> None:
        await self._tokens.revoke_all_for_user(claims.tenant_id, claims.subject)
        await record_audit_event(
            self._audit,
            tenant_id=claims.tenant_id,
            actor_user_id=claims.subject,
            action=AuditAction.TOKEN_REVOKED,
            entity_type="User",
            entity_id=claims.subject,
            payload={"scope": "all_sessions"},
        )


class GetUserProfileUseCase:
    def __init__(self, *, users: IUserRepository) -> None:
        self._users = users

    async def execute(self, *, tenant_id: uuid.UUID, user_id: uuid.UUID) -> UserProfile:
        user = await self._users.get_by_id(tenant_id, user_id)
        if user is None:
            raise EntityNotFoundException("User", user_id)
        return to_user_profile(user)


class ListTenantsUseCase:
    """Platform-administrator tenant listing (RBAC enforced at the API boundary)."""

    def __init__(self, *, tenants: ITenantReader) -> None:
        self._tenants = tenants

    async def execute(self, *, page: int, page_size: int) -> TenantList:
        if page < 1 or not 1 <= page_size <= 100:
            raise InvariantViolationException("Invalid pagination parameters.")
        offset = (page - 1) * page_size
        items = await self._tenants.list_all(limit=page_size, offset=offset)
        total = await self._tenants.count_all()
        return TenantList(
            items=PaginatedList(
                items=[to_tenant_summary(t) for t in items],
                total_count=total,
                page=page,
                page_size=page_size,
            )
        )
