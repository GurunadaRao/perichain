from __future__ import annotations

import hashlib
import uuid

from perichain.application.identity.audit import record_audit_event
from perichain.application.identity.dto import OTPChallengeResult, UserProfile
from perichain.application.identity.mappers import to_user_profile
from perichain.application.identity.policy import IdentityPolicy
from perichain.application.ports.identity import (
    IAuditSink,
    ICacheService,
    IOTPChallengeStore,
    IOTPVerificationService,
)
from perichain.application.ports.repositories import IUserRepository
from perichain.domain.common.events import AuditAction
from perichain.domain.common.exceptions import (
    CrossTenantViolationException,
    EntityNotFoundException,
    InvalidOTPException,
    InvariantViolationException,
    OTPChallengeExpiredException,
    OTPChallengeLockedException,
    OTPDeliveryFailedException,
)
from perichain.domain.identity.models import User
from perichain.domain.identity.otp import OTPChallenge, OTPChannel


class SendOTPUseCase:
    """Issues and delivers a verification code, storing only its digest."""

    def __init__(
        self,
        *,
        users: IUserRepository,
        otp_service: IOTPVerificationService,
        challenges: IOTPChallengeStore,
        cache: ICacheService,
        audit: IAuditSink,
        policy: IdentityPolicy,
    ) -> None:
        self._users = users
        self._otp = otp_service
        self._challenges = challenges
        self._cache = cache
        self._audit = audit
        self._policy = policy

    async def execute(
        self, *, tenant_id: uuid.UUID, user_id: uuid.UUID, channel: OTPChannel
    ) -> OTPChallengeResult:
        user = await self._users.get_by_id(tenant_id, user_id)
        if user is None:
            raise EntityNotFoundException("User", user_id)

        already_verified = user.is_phone_verified if channel is OTPChannel.PHONE else user.is_email_verified
        if already_verified:
            raise InvariantViolationException("This contact channel is already verified.")

        destination = str(user.phone_number if channel is OTPChannel.PHONE else user.email)
        scope = f"{tenant_id}:{user_id}:{channel.value}"
        # Cooldown is per destination, so a corrected phone number can be verified at once.
        # The window count below stays per account and channel, which still caps how many
        # numbers one account can make us text.
        destination_digest = hashlib.sha256(destination.encode("utf-8")).hexdigest()[:16]
        cooldown_key = f"otp:cooldown:{scope}:{destination_digest}"
        if not await self._cache.add_if_absent(
            cooldown_key, "1", self._policy.otp_resend_cooldown_seconds
        ):
            raise InvariantViolationException("Please wait before requesting another verification code.")

        count_key = f"otp:resend-count:{scope}"
        # Atomic increment: concurrent resend requests can never share one slot.
        resend_count = await self._cache.incr_with_ttl(
            count_key, self._policy.otp_resend_window_seconds
        )
        if resend_count > self._policy.otp_max_resends_per_window:
            raise InvariantViolationException("Verification code request limit reached.")

        challenge_id = uuid.uuid4()
        delivery = await self._otp.issue_code(
            challenge_id=challenge_id,
            destination=destination,
            channel=channel,
            code_length=self._policy.otp_code_length,
            ttl_seconds=self._policy.otp_ttl_seconds,
        )

        challenge = OTPChallenge(
            id=challenge_id,
            tenant_id=tenant_id,
            user_id=user_id,
            channel=channel,
            destination=destination,
            hashed_code=delivery.hashed_code,
            expires_at=delivery.expires_at,
            max_attempts=self._policy.otp_max_attempts,
        )
        await self._challenges.save(challenge)
        try:
            await self._otp.deliver(
                challenge_id=challenge_id,
                destination=destination,
                channel=channel,
            )
        except OTPDeliveryFailedException:
            # Nothing arrived: allow an immediate retry (the hourly cap still counts it).
            await self._cache.delete(cooldown_key)
            await self._challenges.delete(challenge_id)
            raise

        await record_audit_event(
            self._audit,
            tenant_id=tenant_id,
            actor_user_id=user_id,
            action=AuditAction.OTP_ISSUED,
            entity_type="OTPChallenge",
            entity_id=challenge_id,
            payload={"channel": channel.value},
        )

        return OTPChallengeResult(
            challenge_id=challenge_id,
            channel=channel.value,
            expires_in_seconds=self._policy.otp_ttl_seconds,
            dev_code=delivery.dev_code,
        )


class VerifyOTPUseCase:
    """Validates a code, enforces the 5-attempt lock, and records the verified contact."""

    def __init__(
        self,
        *,
        users: IUserRepository,
        challenges: IOTPChallengeStore,
        otp_service: IOTPVerificationService,
        audit: IAuditSink,
    ) -> None:
        self._users = users
        self._challenges = challenges
        self._otp = otp_service
        self._audit = audit

    async def execute(
        self, *, tenant_id: uuid.UUID, user_id: uuid.UUID, challenge_id: uuid.UUID, code: str
    ) -> UserProfile:
        # Atomic claim: only one concurrent verifier can obtain the challenge.
        challenge = await self._challenges.try_consume(challenge_id)
        if challenge is None:
            raise EntityNotFoundException("Verification challenge", challenge_id)
        if challenge.tenant_id != tenant_id or challenge.user_id != user_id:
            raise CrossTenantViolationException()

        if challenge.is_locked:
            raise OTPChallengeLockedException()
        if challenge.is_expired():
            raise OTPChallengeExpiredException()
        if challenge.is_consumed:
            raise InvalidOTPException(attempts_remaining=0)

        if not self._otp.verify(challenge.hashed_code, code):
            remaining = challenge.register_failure()
            await self._challenges.save(challenge)
            await record_audit_event(
                self._audit,
                tenant_id=tenant_id,
                actor_user_id=user_id,
                action=AuditAction.OTP_VERIFICATION_FAILED,
                entity_type="OTPChallenge",
                entity_id=challenge_id,
                payload={"attempts_remaining": remaining},
            )
            if remaining == 0:
                raise OTPChallengeLockedException()
            raise InvalidOTPException(attempts_remaining=remaining)

        user = await self._users.get_by_id(tenant_id, user_id)
        if user is None:
            raise EntityNotFoundException("User", user_id)

        self._apply_verification(user, challenge.channel)
        await self._users.save(user)
        # The challenge was atomically removed by try_consume; never re-save it.
        await record_audit_event(
            self._audit,
            tenant_id=tenant_id,
            actor_user_id=user_id,
            action=AuditAction.OTP_VERIFIED,
            entity_type="User",
            entity_id=user_id,
            payload={"channel": challenge.channel.value},
        )
        return to_user_profile(user)

    @staticmethod
    def _apply_verification(user: User, channel: OTPChannel) -> None:
        # Records the verification only. Activation is the admin's decision (approval).
        if channel is OTPChannel.PHONE:
            user.verify_phone()
        else:
            user.verify_email()
