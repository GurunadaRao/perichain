from __future__ import annotations

import uuid
from dataclasses import replace

import pytest

from perichain.domain.common.events import AuditAction, AuditEvent
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.identity.models import User, UserRole, UserStatus, UserVerificationStatus
from perichain.domain.identity.otp import OTPChallenge, OTPChannel
from perichain.domain.identity.value_objects import EmailAddress, HashedPassword, PhoneNumber
from tests.helpers import build_user, future


def test_email_is_normalized_and_validated() -> None:
    assert EmailAddress("  Rama.Rao@Example.COM ").value == "rama.rao@example.com"
    with pytest.raises(InvariantViolationException):
        EmailAddress("not-an-email")


def test_phone_is_normalized_and_validated() -> None:
    assert PhoneNumber("+91 98765-43210").value == "+919876543210"
    with pytest.raises(InvariantViolationException):
        PhoneNumber("abc")


def test_hashed_password_repr_never_leaks_digest() -> None:
    digest = HashedPassword("$argon2id$v=19$m=65536,t=3,p=2$saltsaltsalt$hashhashhashhash")
    assert "argon2" not in repr(digest)
    assert "***" in repr(digest)
    assert digest.value.startswith("$argon2id")


def test_self_registration_role_allowlist_denies_privileged_roles() -> None:
    with pytest.raises(InvariantViolationException):
        User.register(
            tenant_id=uuid.uuid4(),
            email=EmailAddress("admin@example.com"),
            hashed_password=HashedPassword("$argon2id$v=19$m=1,t=1,p=1$saltsaltsalt$hashhashhashhash"),
            full_name="Admin",
            phone_number=PhoneNumber("+919876543210"),
            country="IN",
            role=UserRole.PLATFORM_ADMIN,
        )


def test_user_verification_gates_contract_participation() -> None:
    user = build_user()
    assert user.status is UserStatus.PENDING_VERIFICATION
    assert not user.can_transact()

    user.verify_phone()
    user.verify_email()
    user.activate()

    assert user.verification_status is UserVerificationStatus.PHONE_VERIFIED
    assert user.can_transact()


def test_otp_challenge_locks_after_max_attempts() -> None:
    challenge = OTPChallenge(
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        channel=OTPChannel.PHONE,
        destination="+919876543210",
        hashed_code="a" * 64,
        expires_at=future(5),
        max_attempts=5,
    )
    remaining = [challenge.register_failure() for _ in range(5)]
    assert remaining == [4, 3, 2, 1, 0]
    assert challenge.is_locked
    assert not challenge.is_usable()


def test_otp_challenge_expires() -> None:
    challenge = OTPChallenge(
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        channel=OTPChannel.EMAIL,
        destination="user@example.com",
        hashed_code="b" * 64,
        expires_at=future(-1),
    )
    assert challenge.is_expired()
    assert not challenge.is_usable()


def test_audit_event_hash_chain_detects_tampering() -> None:
    first = AuditEvent.create(
        tenant_id=uuid.uuid4(),
        actor_user_id=uuid.uuid4(),
        action=AuditAction.USER_REGISTERED,
        entity_type="User",
        entity_id=uuid.uuid4(),
        correlation_id="corr-123",
    )
    second = AuditEvent.create(
        tenant_id=first.tenant_id,
        actor_user_id=first.actor_user_id,
        action=AuditAction.OTP_VERIFIED,
        entity_type="User",
        entity_id=first.entity_id,
        correlation_id="corr-123",
        previous_hash=first.hash,
    )
    assert first.verify_integrity()
    assert second.verify_integrity()
    assert second.previous_hash == first.hash
    assert not replace(second, payload={"tampered": True}).verify_integrity()
