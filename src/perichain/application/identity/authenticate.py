from __future__ import annotations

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
    IPasswordHasher,
    ITokenService,
    TokenPair,
)
from perichain.application.ports.repositories import ITenantReader, IUserRepository
from perichain.domain.common.events import AuditAction
from perichain.domain.common.exceptions import (
    DomainException,
    EntityNotFoundException,
    InvalidCredentialsException,
    InvariantViolationException,
)
from perichain.domain.identity.value_objects import EmailAddress

SYSTEM_TENANT_ID = uuid.UUID(int=0)


class AuthenticateUserUseCase:
    """Verifies credentials and issues a short-lived access / rotating refresh pair."""

    def __init__(
        self,
        *,
        users: IUserRepository,
        hasher: IPasswordHasher,
        tokens: ITokenService,
        audit: IAuditSink,
        policy: IdentityPolicy,
    ) -> None:
        self._users = users
        self._hasher = hasher
        self._tokens = tokens
        self._audit = audit
        self._policy = policy

    async def execute(self, *, email: str, password: str) -> AuthenticationResult:
        email_vo = EmailAddress(email)
        user = await self._users.get_by_email(email_vo)

        if user is None:
            await self._audit_failure(tenant_id=SYSTEM_TENANT_ID, actor=None, reason="unknown_subject")
            raise InvalidCredentialsException()

        if not self._hasher.verify(password, user.hashed_password):
            user.record_failed_login(
                max_attempts=self._policy.login_max_attempts,
                lock_minutes=self._policy.login_lock_minutes,
            )
            await self._users.save(user)
            await self._audit_failure(
                tenant_id=user.tenant_id, actor=user.id, reason="credential_mismatch"
            )
            raise InvalidCredentialsException()

        try:
            user.ensure_can_authenticate()
        except DomainException:
            await self._audit_failure(tenant_id=user.tenant_id, actor=user.id, reason="account_state")
            raise InvalidCredentialsException() from None

        access = self._tokens.create_access_token(user)
        refresh_token = await self._tokens.issue_refresh_token(user)
        user.record_successful_login()
        await self._users.save(user)

        await record_audit_event(
            self._audit,
            tenant_id=user.tenant_id,
            actor_user_id=user.id,
            action=AuditAction.USER_LOGGED_IN,
            entity_type="User",
            entity_id=user.id,
        )

        return AuthenticationResult(
            tokens=TokenPair(
                access_token=access.token,
                refresh_token=refresh_token,
                access_token_expires_in_seconds=access.expires_in_seconds,
            ),
            user=to_user_profile(user),
        )

    async def _audit_failure(
        self, *, tenant_id: uuid.UUID, actor: uuid.UUID | None, reason: str
    ) -> None:
        """Records failure metadata only; never emails, passwords or tokens."""
        await record_audit_event(
            self._audit,
            tenant_id=tenant_id,
            actor_user_id=actor,
            action=AuditAction.LOGIN_FAILED,
            entity_type="User",
            entity_id=actor,
            payload={"reason": reason},
        )


class RefreshAccessTokenUseCase:
    """Rotates a refresh token and issues a fresh access token."""

    def __init__(self, *, users: IUserRepository, tokens: ITokenService, audit: IAuditSink) -> None:
        self._users = users
        self._tokens = tokens
        self._audit = audit

    async def execute(self, *, refresh_token: str) -> AuthenticationResult:
        context = await self._tokens.rotate_refresh_token(refresh_token)
        user = await self._users.get_by_id(context.tenant_id, context.subject)
        if user is None:
            raise InvalidCredentialsException()
        user.ensure_can_authenticate()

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
