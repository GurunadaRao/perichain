from __future__ import annotations

import uuid
from dataclasses import dataclass, replace

from perichain.application.identity.audit import record_audit_event
from perichain.application.ports.identity import IAuditSink
from perichain.application.ports.repositories import (
    IBusinessProfileRepository,
    IRegistrationApplicationRepository,
    IUserRepository,
)
from perichain.domain.common.events import AuditAction
from perichain.domain.common.exceptions import (
    EntityNotFoundException,
    RegistrationRejectedException,
)
from perichain.domain.identity.models import User
from perichain.domain.identity.registration import MAX_SUBMISSIONS, RegistrationApplication
from perichain.domain.identity.value_objects import PhoneNumber
from perichain.domain.registry.profile import BusinessProfile


@dataclass(frozen=True, slots=True)
class OnboardingStatus:
    step: str
    email_verified: bool
    phone_verified: bool
    submissions_remaining: int
    rejection_reason: str | None


class _OnboardingUseCase:
    def __init__(
        self,
        *,
        users: IUserRepository,
        applications: IRegistrationApplicationRepository,
        audit: IAuditSink,
    ) -> None:
        self._users = users
        self._applications = applications
        self._audit = audit

    async def _load(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID
    ) -> tuple[User, RegistrationApplication]:
        user = await self._users.get_by_id(tenant_id, user_id)
        application = await self._applications.get_for_user(tenant_id, user_id)
        if user is None or application is None:
            raise EntityNotFoundException("Registration application", user_id)
        return user, application

    async def _sync(self, user: User, application: RegistrationApplication) -> None:
        """Brings the stored step in line with verifications recorded on the user."""
        if application.sync_verification(
            email_verified=user.is_email_verified, phone_verified=user.is_phone_verified
        ):
            await self._applications.save(application)
            await self._record_step(user, application)

    async def _record_step(self, user: User, application: RegistrationApplication) -> None:
        await record_audit_event(
            self._audit,
            tenant_id=user.tenant_id,
            actor_user_id=user.id,
            action=AuditAction.ONBOARDING_STEP_COMPLETED,
            entity_type="RegistrationApplication",
            entity_id=application.id,
            payload={"step": application.step.value},
        )

    @staticmethod
    def _status(user: User, application: RegistrationApplication) -> OnboardingStatus:
        return OnboardingStatus(
            step=application.step.value,
            email_verified=user.is_email_verified,
            phone_verified=user.is_phone_verified,
            submissions_remaining=MAX_SUBMISSIONS - application.submission_count,
            rejection_reason=application.rejection_reason,
        )


class GetOnboardingStatusUseCase(_OnboardingUseCase):
    async def execute(self, *, tenant_id: uuid.UUID, user_id: uuid.UUID) -> OnboardingStatus:
        user, application = await self._load(tenant_id, user_id)
        await self._sync(user, application)
        return self._status(user, application)


class ConfirmContactUseCase(_OnboardingUseCase):
    """Step 2: confirm the phone given at registration, or replace it.

    A replacement resets phone verification. If the new number already belongs to
    another account the observable result is the same as for success (step
    CONTACT_DONE, phone unverified) and the stored number is kept, so neither this
    response nor a later status read reveals which numbers are registered. That
    account's owner is never contacted.
    """

    async def execute(
        self, *, tenant_id: uuid.UUID, user_id: uuid.UUID, phone_number: str
    ) -> OnboardingStatus:
        user, application = await self._load(tenant_id, user_id)
        await self._sync(user, application)
        phone = PhoneNumber(phone_number)

        if phone == user.phone_number:
            application.confirm_contact(phone_verified=user.is_phone_verified)
        else:
            application.confirm_contact(phone_verified=False)  # rejects a wrong step first
            candidate = replace(user)  # never mutate the stored user until the write succeeds
            candidate.change_phone(phone)
            try:
                await self._users.save(candidate)
                user = candidate
            except RegistrationRejectedException:
                # Taken by another account (the unique constraint decides, across tenants).
                user.reset_phone_verification()
                await self._users.save(user)

        await self._applications.save(application)
        await self._record_step(user, application)
        return self._status(user, application)


class SubmitDesignationUseCase(_OnboardingUseCase):
    """Step 3: business details and evidence, sent for admin review.

    A rejected application returns here with the reason; the user fixes the details and
    submits again, up to ``MAX_SUBMISSIONS`` times in total.
    """

    def __init__(
        self,
        *,
        users: IUserRepository,
        applications: IRegistrationApplicationRepository,
        profiles: IBusinessProfileRepository,
        audit: IAuditSink,
    ) -> None:
        super().__init__(users=users, applications=applications, audit=audit)
        self._profiles = profiles

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        legal_name: str,
        gstin: str | None,
        land_identifier: str | None,
        address_line: str,
        pin_code: str,
        state: str,
    ) -> OnboardingStatus:
        user, application = await self._load(tenant_id, user_id)
        await self._sync(user, application)
        existing = await self._profiles.get_for_tenant(tenant_id)
        # Built first so invalid details never consume one of the submissions.
        profile = BusinessProfile(
            tenant_id=tenant_id,
            role=user.role,
            legal_name=legal_name,
            gstin=gstin,
            land_identifier=land_identifier,
            address_line=address_line,
            pin_code=pin_code,
            state=state,
            country=user.country,
        )
        if existing is not None:
            profile.id = existing.id
            profile.created_at = existing.created_at
        application.submit()

        await self._profiles.save(profile)
        await self._applications.save(application)
        await record_audit_event(
            self._audit,
            tenant_id=tenant_id,
            actor_user_id=user.id,
            action=AuditAction.ONBOARDING_SUBMITTED,
            entity_type="RegistrationApplication",
            entity_id=application.id,
            payload={"submission": application.submission_count},
        )
        return self._status(user, application)
