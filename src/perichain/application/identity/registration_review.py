from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from perichain.application.identity.audit import record_audit_event
from perichain.application.ports.geocoding import IGeocoder
from perichain.application.ports.identity import IAuditSink
from perichain.application.ports.repositories import (
    IBusinessProfileRepository,
    IRegistrationApplicationRepository,
    IUserRepository,
)
from perichain.application.ports.shipments import ICarrierDirectory
from perichain.domain.common.events import AuditAction
from perichain.domain.common.exceptions import EntityNotFoundException, InvariantViolationException
from perichain.domain.identity.models import User
from perichain.domain.identity.registration import RegistrationApplication
from perichain.domain.registry.profile import BusinessProfile


@dataclass(frozen=True, slots=True)
class RegistrationReview:
    """What a platform admin sees when deciding on one application."""

    application_id: uuid.UUID
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    email: str
    full_name: str
    phone_number: str
    role: str
    step: str
    submission_count: int
    legal_name: str | None
    gstin: str | None
    land_identifier: str | None
    address_line: str | None
    pin_code: str | None
    state: str | None


@dataclass(frozen=True, slots=True)
class RegistrationReviewList:
    items: list[RegistrationReview]
    total_count: int
    page: int
    page_size: int


def _review(
    application: RegistrationApplication, user: User, profile: BusinessProfile | None
) -> RegistrationReview:
    return RegistrationReview(
        application_id=application.id,
        tenant_id=application.tenant_id,
        user_id=application.user_id,
        email=str(user.email),
        full_name=user.full_name,
        phone_number=str(user.phone_number),
        role=user.role.value,
        step=application.step.value,
        submission_count=application.submission_count,
        legal_name=profile.legal_name if profile else None,
        gstin=profile.gstin if profile else None,
        land_identifier=profile.land_identifier if profile else None,
        address_line=profile.address_line if profile else None,
        pin_code=profile.pin_code if profile else None,
        state=profile.state if profile else None,
    )


class _ReviewUseCase:
    """Runs in a platform-scope session (RLS lets it read and update across tenants)."""

    def __init__(
        self,
        *,
        users: IUserRepository,
        applications: IRegistrationApplicationRepository,
        profiles: IBusinessProfileRepository,
        audit: IAuditSink,
    ) -> None:
        self._users = users
        self._applications = applications
        self._profiles = profiles
        self._audit = audit

    async def _load(
        self, application_id: uuid.UUID
    ) -> tuple[RegistrationApplication, User, BusinessProfile | None]:
        application = await self._applications.get_by_id(application_id)
        if application is None:
            raise EntityNotFoundException("Registration application", application_id)
        user = await self._users.get_by_id(application.tenant_id, application.user_id)
        if user is None:
            raise EntityNotFoundException("Registration application", application_id)
        return application, user, await self._profiles.get_for_tenant(application.tenant_id)


class ListRegistrationsUseCase(_ReviewUseCase):
    async def execute(self, *, page: int, page_size: int) -> RegistrationReviewList:
        if page < 1 or not 1 <= page_size <= 100:
            raise InvariantViolationException("Invalid pagination parameters.")
        applications, total = await self._applications.list_submitted(
            limit=page_size, offset=(page - 1) * page_size
        )
        items = []
        for application in applications:
            user = await self._users.get_by_id(application.tenant_id, application.user_id)
            if user is not None:
                profile = await self._profiles.get_for_tenant(application.tenant_id)
                items.append(_review(application, user, profile))
        return RegistrationReviewList(items=items, total_count=total, page=page, page_size=page_size)


class ApproveRegistrationUseCase(_ReviewUseCase):
    """One transaction (the request's): application, user and profile change together.

    The profile is geocoded here. An unknown PIN still approves the business (VERIFIED)
    but leaves ``geocode_status='FAILED'``, so it is not searchable until it is fixed.
    No search rows are written: listings need an approved profile, so none exist yet.
    """

    def __init__(self, *, geocoder: IGeocoder, carriers: ICarrierDirectory, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._geocoder = geocoder
        self._carriers = carriers

    async def execute(self, *, application_id: uuid.UUID, admin_id: uuid.UUID) -> RegistrationReview:
        application, user, profile = await self._load(application_id)
        application.approve()  # step check first: a wrong step is a 409, not missing details
        if profile is None:  # cannot be SUBMITTED without one; guard against bad data
            raise InvariantViolationException("The application has no business details.")
        user.mark_kyc_verified()  # KYC_VERIFIED and ACTIVE
        profile.verify()
        found = self._geocoder.lookup(country=profile.country, pin_code=profile.pin_code)
        profile.set_location(found.latitude if found else None, found.longitude if found else None)
        await self._applications.save(application)
        await self._users.save(user)
        await self._profiles.save(profile)
        await self._carriers.sync(profile)
        await record_audit_event(
            self._audit,
            tenant_id=application.tenant_id,
            actor_user_id=admin_id,
            action=AuditAction.ONBOARDING_APPROVED,
            entity_type="RegistrationApplication",
            entity_id=application.id,
        )
        return _review(application, user, profile)


class RejectRegistrationUseCase(_ReviewUseCase):
    async def execute(
        self, *, application_id: uuid.UUID, admin_id: uuid.UUID, reason: str
    ) -> RegistrationReview:
        application, user, profile = await self._load(application_id)
        application.reject(reason)
        await self._applications.save(application)
        await record_audit_event(
            self._audit,
            tenant_id=application.tenant_id,
            actor_user_id=admin_id,
            action=AuditAction.ONBOARDING_REJECTED,
            entity_type="RegistrationApplication",
            entity_id=application.id,
            payload={"submission": application.submission_count},
        )
        return _review(application, user, profile)
