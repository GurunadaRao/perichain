from __future__ import annotations

import pytest

from perichain.application.identity.authenticate import AuthenticateUserUseCase
from perichain.application.identity.dto import RegisterUserCommand
from perichain.application.identity.otp import SendOTPUseCase, VerifyOTPUseCase
from perichain.application.identity.register_user import RegisterUserUseCase
from perichain.domain.common.exceptions import (
    InvalidCredentialsException,
    InvalidOTPException,
    OTPChallengeLockedException,
)
from perichain.domain.identity.models import UserRole
from perichain.domain.identity.otp import OTPChannel
from perichain.infrastructure.bootstrap import AppServices
from tests.helpers import unique_phone


def _repositories(services: AppServices):
    return (
        services.user_repository_factory(None),  # type: ignore[arg-type]
        services.tenant_repository_factory(None),  # type: ignore[arg-type]
        services.audit_factory(None),  # type: ignore[arg-type]
    )


def _otp_use_cases(services: AppServices) -> tuple[SendOTPUseCase, VerifyOTPUseCase]:
    users, _, audit = _repositories(services)
    return (
        SendOTPUseCase(
            users=users,
            otp_service=services.otp_service,
            challenges=services.challenge_store,
            cache=services.cache,
            audit=audit,
            policy=services.policy,
        ),
        VerifyOTPUseCase(
            users=users,
            challenges=services.challenge_store,
            otp_service=services.otp_service,
            audit=audit,
        ),
    )


async def _register(
    services: AppServices, email: str = "farmer@example.com", phone: str | None = None
):
    users, tenants, audit = _repositories(services)
    use_case = RegisterUserUseCase(
        users=users,
        tenants=tenants,
        applications=services.registration_repository_factory(None),  # type: ignore[arg-type]
        hasher=services.password_hasher,
        audit=audit,
    )
    return await use_case.execute(
        RegisterUserCommand(
            tenant_name="Test FPO",
            full_name="Test Farmer",
            email=email,
            password="StrongPassword!234",
            phone_number=phone or unique_phone(),
            country="IN",
            role=UserRole.FARMER,
        )
    )


@pytest.mark.asyncio
async def test_registration_creates_tenant_and_application(services: AppServices) -> None:
    first = await _register(services)
    users, tenants, _ = _repositories(services)
    assert await tenants.get_by_id(first.tenant_id) is not None
    assert await users.get_by_id(first.tenant_id, first.user_id) is not None
    application = await services.registration_repository_factory(None).get_for_user(  # type: ignore[arg-type]
        first.tenant_id, first.user_id
    )
    assert application is not None and application.step.value == "STEP1_DONE"


@pytest.mark.asyncio
@pytest.mark.parametrize("collide_on", ["email", "phone", "equivalent_phone_format"])
async def test_taken_contact_looks_like_success_and_stores_nothing(
    services: AppServices, collide_on: str
) -> None:
    first = await _register(services, email="owner@example.com", phone="+919812345678")
    email = "owner@example.com" if collide_on == "email" else "other@example.com"
    phone = {"email": None, "phone": "+919812345678", "equivalent_phone_format": "09812345678"}[
        collide_on
    ]

    again = await _register(services, email=email, phone=phone)

    users, tenants, _ = _repositories(services)
    assert again.status == first.status and again.verification_status == first.verification_status
    assert again.user_id != first.user_id  # fresh ids that refer to nothing
    assert await tenants.get_by_id(again.tenant_id) is None
    assert await users.get_by_id(again.tenant_id, again.user_id) is None


@pytest.mark.asyncio
async def test_otp_verification_flow(services: AppServices) -> None:
    registered = await _register(services)
    send, verify = _otp_use_cases(services)

    phone = await send.execute(
        tenant_id=registered.tenant_id,
        user_id=registered.user_id,
        channel=OTPChannel.PHONE,
    )
    assert phone.dev_code is not None
    assert len(phone.dev_code) == services.policy.otp_code_length

    await verify.execute(
        tenant_id=registered.tenant_id,
        user_id=registered.user_id,
        challenge_id=phone.challenge_id,
        code=phone.dev_code,
    )

    email = await send.execute(
        tenant_id=registered.tenant_id,
        user_id=registered.user_id,
        channel=OTPChannel.EMAIL,
    )
    profile = await verify.execute(
        tenant_id=registered.tenant_id,
        user_id=registered.user_id,
        challenge_id=email.challenge_id,
        code=email.dev_code or "",
    )

    # Verifying contacts no longer activates the account: only admin approval does.
    assert profile.status == "PENDING_VERIFICATION"
    assert profile.can_transact is False
    assert profile.verification_status == "PHONE_VERIFIED"


@pytest.mark.asyncio
async def test_otp_five_attempt_lock(services: AppServices) -> None:
    registered = await _register(services)
    send, verify = _otp_use_cases(services)

    challenge = await send.execute(
        tenant_id=registered.tenant_id,
        user_id=registered.user_id,
        channel=OTPChannel.PHONE,
    )
    wrong = "000000" if challenge.dev_code != "000000" else "111111"
    attempt = dict(
        tenant_id=registered.tenant_id,
        user_id=registered.user_id,
        challenge_id=challenge.challenge_id,
    )

    # First N-1 failures report the remaining attempts.
    for expected_remaining in range(services.policy.otp_max_attempts - 1, 0, -1):
        with pytest.raises(InvalidOTPException) as exc_info:
            await verify.execute(**attempt, code=wrong)
        assert exc_info.value.attempts_remaining == expected_remaining

    # The Nth failure locks the challenge.
    with pytest.raises(OTPChallengeLockedException):
        await verify.execute(**attempt, code=wrong)

    # Once locked, even the correct code is rejected.
    with pytest.raises(OTPChallengeLockedException):
        await verify.execute(**attempt, code=challenge.dev_code or "")


@pytest.mark.asyncio
async def test_authentication_issues_tokens_and_rejects_bad_password(services: AppServices) -> None:
    registered = await _register(services)
    users, tenants, audit = _repositories(services)
    use_case = AuthenticateUserUseCase(
        users=users,
        tenants=tenants,
        hasher=services.password_hasher,
        tokens=services.token_service,
        audit=audit,
        policy=services.policy,
        cache=services.cache,
        security_events=services.security_events,
    )

    with pytest.raises(InvalidCredentialsException):
        await use_case.execute(email=registered.email, password="wrong-password")

    result = await use_case.execute(email=registered.email, password="StrongPassword!234")
    assert result.tokens.access_token
    assert result.tokens.refresh_token
    assert result.tokens.access_token_expires_in_seconds <= 900
    assert result.user.email == registered.email
