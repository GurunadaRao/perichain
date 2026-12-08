from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass

from perichain.application.identity.audit import record_audit_event
from perichain.application.identity.authenticate import login_lock_keys
from perichain.application.identity.policy import IdentityPolicy
from perichain.application.ports.identity import (
    IAuditSink,
    ICacheService,
    IOTPVerificationService,
    IPasswordHasher,
    ITokenService,
)
from perichain.application.ports.repositories import IUserRepository
from perichain.domain.common.events import AuditAction
from perichain.domain.common.exceptions import InvalidOTPException
from perichain.domain.identity.models import User, UserStatus, UserVerificationStatus
from perichain.domain.identity.otp import OTPChannel
from perichain.domain.identity.value_objects import EmailAddress


def _keys(email: EmailAddress) -> dict[str, str]:
    digest = hashlib.sha256(str(email).lower().encode("utf-8")).hexdigest()[:32]
    return {name: f"auth:pwreset:{name}:{digest}" for name in ("cooldown", "count", "code", "tries")}


def _may_reset(user: User) -> bool:
    return (
        user.status not in (UserStatus.SUSPENDED, UserStatus.DEACTIVATED)
        and user.verification_status is not UserVerificationStatus.REJECTED
    )


@dataclass(frozen=True, slots=True)
class ResetDelivery:
    """A code waiting to be sent, after the response has gone out."""

    challenge_id: uuid.UUID
    destination: str
    dev_code: str | None


class RequestPasswordResetUseCase:
    """Emails a reset code. The caller answers the same way whether or not it returns one,
    and sends it after responding, so neither body nor timing reveals which emails exist."""

    def __init__(
        self,
        *,
        users: IUserRepository,
        otp_service: IOTPVerificationService,
        cache: ICacheService,
        policy: IdentityPolicy,
    ) -> None:
        self._users = users
        self._otp = otp_service
        self._cache = cache
        self._policy = policy

    async def execute(self, *, email: str) -> ResetDelivery | None:
        address = EmailAddress(email)
        keys = _keys(address)
        if not await self._cache.add_if_absent(
            keys["cooldown"], "1", self._policy.otp_resend_cooldown_seconds
        ):
            return None
        sent = await self._cache.incr_with_ttl(keys["count"], self._policy.otp_resend_window_seconds)
        if sent > self._policy.otp_max_resends_per_window:
            return None
        user = await self._users.get_by_email(address)
        if user is None or not _may_reset(user):
            return None

        challenge_id = uuid.uuid4()
        issued = await self._otp.issue_code(
            challenge_id=challenge_id,
            destination=str(user.email),
            channel=OTPChannel.EMAIL,
            code_length=self._policy.otp_code_length,
            ttl_seconds=self._policy.otp_ttl_seconds,
        )
        await self._cache.set(keys["code"], issued.hashed_code, self._policy.otp_ttl_seconds)
        await self._cache.delete(keys["tries"])
        return ResetDelivery(challenge_id, str(user.email), issued.dev_code)


class ResetPasswordUseCase:
    """Sets a new password from the emailed code and ends every existing session."""

    def __init__(
        self,
        *,
        users: IUserRepository,
        otp_service: IOTPVerificationService,
        cache: ICacheService,
        hasher: IPasswordHasher,
        tokens: ITokenService,
        audit: IAuditSink,
        policy: IdentityPolicy,
    ) -> None:
        self._users = users
        self._otp = otp_service
        self._cache = cache
        self._hasher = hasher
        self._tokens = tokens
        self._audit = audit
        self._policy = policy

    async def execute(self, *, email: str, code: str, new_password: str, client_ip: str) -> None:
        address = EmailAddress(email)
        keys = _keys(address)
        # Counted whether or not a code exists, so unknown emails behave the same.
        tries = await self._cache.incr_with_ttl(keys["tries"], self._policy.otp_ttl_seconds)
        if tries > self._policy.otp_max_attempts:
            raise InvalidOTPException(attempts_remaining=0)
        stored = await self._cache.get(keys["code"])
        if stored is None or not self._otp.verify(stored, code):
            raise InvalidOTPException(attempts_remaining=self._policy.otp_max_attempts - tries)
        if await self._cache.consume(keys["code"]) is None:  # a concurrent request used it
            raise InvalidOTPException(attempts_remaining=0)
        user = await self._users.get_by_email(address)
        if user is None or not _may_reset(user):
            raise InvalidOTPException(attempts_remaining=0)

        user.hashed_password = await self._hasher.ahash(new_password)
        user.record_successful_login()  # clears any account lock
        await self._users.save(user)
        await self._tokens.revoke_all_for_user(user.tenant_id, user.id)
        for key in login_lock_keys(address, client_ip):
            await self._cache.delete(key)
        await record_audit_event(
            self._audit,
            tenant_id=user.tenant_id,
            actor_user_id=user.id,
            action=AuditAction.PASSWORD_RESET,
            entity_type="User",
            entity_id=user.id,
        )
