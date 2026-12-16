from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.ports.repositories import (
    IBusinessProfileRepository,
    IListingRepository,
    IRegistrationApplicationRepository,
    ITenantRepository,
    IUserRepository,
)
from perichain.domain.common.exceptions import (
    CrossTenantViolationException,
    RegistrationRejectedException,
)
from perichain.domain.identity.models import (
    Tenant,
    TenantStatus,
    User,
    UserRole,
    UserStatus,
    UserVerificationStatus,
)
from perichain.domain.identity.registration import OnboardingStep, RegistrationApplication
from perichain.domain.identity.value_objects import EmailAddress, HashedPassword, PhoneNumber
from perichain.domain.registry.listing import Listing
from perichain.domain.registry.profile import BusinessProfile, ProfileStatus
from perichain.infrastructure.database.models import (
    BusinessProfileModel,
    ListingModel,
    RegistrationApplicationModel,
    TenantModel,
    UserModel,
)
from perichain.infrastructure.persistence.sqlalchemy_inventory import reconcile_reserved


def _tenant_to_domain(row: TenantModel) -> Tenant:
    return Tenant(
        id=row.id,
        name=row.name,
        status=TenantStatus(row.status),
        settings=dict(row.settings or {}),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _user_to_domain(row: UserModel) -> User:
    return User(
        id=row.id,
        tenant_id=row.tenant_id,
        email=EmailAddress(row.email),
        hashed_password=HashedPassword(row.hashed_password),
        full_name=row.full_name,
        phone_number=PhoneNumber(row.phone_number),
        country=row.country,
        role=UserRole(row.role),
        status=UserStatus(row.status),
        verification_status=UserVerificationStatus(row.verification_status),
        is_email_verified=row.is_email_verified,
        is_phone_verified=row.is_phone_verified,
        failed_login_attempts=row.failed_login_attempts,
        locked_until=row.locked_until,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SQLAlchemyTenantRepository(ITenantRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, tenant_id: uuid.UUID) -> Tenant | None:
        row = await self._session.get(TenantModel, tenant_id)
        return _tenant_to_domain(row) if row else None

    async def list_all(self, *, limit: int, offset: int) -> list[Tenant]:
        rows = (
            await self._session.execute(select(TenantModel).order_by(TenantModel.created_at).limit(limit).offset(offset))
        ).scalars().all()
        return [_tenant_to_domain(r) for r in rows]

    async def count_all(self) -> int:
        return int((await self._session.execute(select(func.count(TenantModel.id)))).scalar_one())

    async def save(self, tenant: Tenant) -> None:
        row = await self._session.get(TenantModel, tenant.id)
        if row is None:
            row = TenantModel(id=tenant.id)
            self._session.add(row)
        row.name = tenant.name
        row.status = tenant.status.value
        row.settings = dict(tenant.settings)
        row.created_at = tenant.created_at
        row.updated_at = tenant.updated_at
        await self._session.flush()


class SQLAlchemyUserRepository(IUserRepository):
    """Tenant-scoped repository. Every query filters by tenant_id (zero-leak rule)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> User | None:
        result = await self._session.execute(
            select(UserModel).where(UserModel.tenant_id == tenant_id, UserModel.id == user_id)
        )
        row = result.scalar_one_or_none()
        return _user_to_domain(row) if row else None

    async def get_by_email(self, email: EmailAddress) -> User | None:
        result = await self._session.execute(select(UserModel).where(UserModel.email == email.value))
        row = result.scalar_one_or_none()
        return _user_to_domain(row) if row else None

    async def email_exists(self, email: EmailAddress) -> bool:
        result = await self._session.execute(
            select(func.count(UserModel.id)).where(UserModel.email == email.value)
        )
        return int(result.scalar_one()) > 0

    async def phone_exists(
        self, phone: PhoneNumber, *, excluding_user_id: uuid.UUID | None = None
    ) -> bool:
        query = select(func.count(UserModel.id)).where(UserModel.phone_number == phone.value)
        if excluding_user_id is not None:
            query = query.where(UserModel.id != excluding_user_id)
        return int((await self._session.execute(query)).scalar_one()) > 0

    async def stale_phone_claim(self, phone: PhoneNumber, *, created_before: datetime) -> User | None:
        row = (
            await self._session.execute(
                select(UserModel)
                .where(
                    UserModel.phone_number == phone.value,
                    UserModel.is_phone_verified.is_(False),
                    UserModel.status == UserStatus.PENDING_VERIFICATION.value,
                    UserModel.created_at < created_before,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        return _user_to_domain(row) if row else None

    async def list_for_tenant(self, tenant_id: uuid.UUID, *, limit: int, offset: int) -> list[User]:
        rows = (
            await self._session.execute(
                select(UserModel)
                .where(UserModel.tenant_id == tenant_id)
                .order_by(UserModel.created_at)
                .limit(limit)
                .offset(offset)
            )
        ).scalars().all()
        return [_user_to_domain(r) for r in rows]

    async def count_for_tenant(self, tenant_id: uuid.UUID) -> int:
        result = await self._session.execute(
            select(func.count(UserModel.id)).where(UserModel.tenant_id == tenant_id)
        )
        return int(result.scalar_one())

    async def save(self, user: User) -> None:
        try:
            # Savepoint opened BEFORE any change: begin_nested() flushes pending state first,
            # so a violation must not be able to surface outside it. Rolling back only this
            # write leaves the request's transaction (and its RLS settings) usable for a
            # caller that handles the rejection (onboarding phone change).
            async with self._session.begin_nested():
                row = await self._session.get(UserModel, user.id)
                if row is None:
                    row = UserModel(id=user.id, tenant_id=user.tenant_id)
                    self._session.add(row)
                elif row.tenant_id != user.tenant_id:
                    # Defense in depth: a tenant-scoped entity must never be rewritten
                    # under a different tenant, even if a caller bypasses the use case.
                    raise CrossTenantViolationException()
                row.email = user.email.value
                row.hashed_password = user.hashed_password.value
                row.full_name = user.full_name
                row.phone_number = user.phone_number.value
                row.country = user.country
                row.role = user.role.value
                row.status = user.status.value
                row.verification_status = user.verification_status.value
                row.is_email_verified = user.is_email_verified
                row.is_phone_verified = user.is_phone_verified
                row.failed_login_attempts = user.failed_login_attempts
                row.locked_until = user.locked_until
                row.created_at = user.created_at
                row.updated_at = user.updated_at
                await self._session.flush()
        except IntegrityError:
            # Unique-constraint race -> same non-enumerable response as the
            # pre-check, never a raw database error in the API envelope.
            raise RegistrationRejectedException() from None


def _application_to_domain(row: RegistrationApplicationModel) -> RegistrationApplication:
    return RegistrationApplication(
        id=row.id,
        tenant_id=row.tenant_id,
        user_id=row.user_id,
        step=OnboardingStep(row.step),
        submission_count=row.submission_count,
        rejection_reason=row.rejection_reason,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SQLAlchemyRegistrationApplicationRepository(IRegistrationApplicationRepository):
    """Tenant-scoped; RLS also pins rows to the caller's tenant (platform may review)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_for_user(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID
    ) -> RegistrationApplication | None:
        row = (
            await self._session.execute(
                select(RegistrationApplicationModel).where(
                    RegistrationApplicationModel.tenant_id == tenant_id,
                    RegistrationApplicationModel.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        return _application_to_domain(row) if row else None

    async def get_by_id(self, application_id: uuid.UUID) -> RegistrationApplication | None:
        row = await self._session.get(RegistrationApplicationModel, application_id)
        return _application_to_domain(row) if row else None

    async def list_submitted(
        self, *, limit: int, offset: int
    ) -> tuple[list[RegistrationApplication], int]:
        submitted = RegistrationApplicationModel.step == OnboardingStep.SUBMITTED.value
        rows = (
            await self._session.execute(
                select(RegistrationApplicationModel)
                .where(submitted)
                .order_by(RegistrationApplicationModel.updated_at)
                .limit(limit)
                .offset(offset)
            )
        ).scalars().all()
        total = (
            await self._session.execute(
                select(func.count(RegistrationApplicationModel.id)).where(submitted)
            )
        ).scalar_one()
        return [_application_to_domain(r) for r in rows], int(total)

    async def save(self, application: RegistrationApplication) -> None:
        row = await self._session.get(RegistrationApplicationModel, application.id)
        if row is None:
            row = RegistrationApplicationModel(
                id=application.id, tenant_id=application.tenant_id, user_id=application.user_id
            )
            self._session.add(row)
        elif row.tenant_id != application.tenant_id:
            raise CrossTenantViolationException()
        row.step = application.step.value
        row.submission_count = application.submission_count
        row.rejection_reason = application.rejection_reason
        row.created_at = application.created_at
        row.updated_at = application.updated_at
        await self._session.flush()


def _profile_to_domain(row: BusinessProfileModel) -> BusinessProfile:
    return BusinessProfile(
        id=row.id,
        tenant_id=row.tenant_id,
        role=UserRole(row.role),
        legal_name=row.legal_name,
        gstin=row.gstin,
        land_identifier=row.land_identifier,
        address_line=row.address_line,
        pin_code=row.pin_code,
        state=row.state,
        country=row.country,
        status=ProfileStatus(row.status),
        geocode_status=row.geocode_status,
        latitude=row.latitude,
        longitude=row.longitude,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SQLAlchemyBusinessProfileRepository(IBusinessProfileRepository):
    """One profile per tenant; RLS keeps it private to the tenant (and platform review)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_for_tenant(self, tenant_id: uuid.UUID) -> BusinessProfile | None:
        row = (
            await self._session.execute(
                select(BusinessProfileModel).where(BusinessProfileModel.tenant_id == tenant_id)
            )
        ).scalar_one_or_none()
        return _profile_to_domain(row) if row else None

    async def save(self, profile: BusinessProfile) -> None:
        row = await self._session.get(BusinessProfileModel, profile.id)
        if row is None:
            row = BusinessProfileModel(id=profile.id, tenant_id=profile.tenant_id)
            self._session.add(row)
        elif row.tenant_id != profile.tenant_id:
            raise CrossTenantViolationException()
        row.role = profile.role.value
        row.legal_name = profile.legal_name
        row.gstin = profile.gstin
        row.land_identifier = profile.land_identifier
        row.address_line = profile.address_line
        row.pin_code = profile.pin_code
        row.state = profile.state
        row.country = profile.country
        row.status = profile.status.value
        row.geocode_status = profile.geocode_status
        row.latitude = profile.latitude
        row.longitude = profile.longitude
        row.created_at = profile.created_at
        row.updated_at = profile.updated_at
        await self._session.flush()


def _listing_to_domain(row: ListingModel) -> Listing:
    return Listing(
        id=row.id,
        tenant_id=row.tenant_id,
        profile_id=row.profile_id,
        product_category=row.product_category,
        available_kg=row.available_kg,
        reserved_kg=row.reserved_kg,
        unit=row.unit,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SQLAlchemyListingRepository(IListingRepository):
    """Tenant-private; the tenant policy is the only reader (no platform, no cross-tenant)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_tenant(self, tenant_id: uuid.UUID) -> list[Listing]:
        await reconcile_reserved(self._session)  # reserved_kg follows the active reservations
        rows = (
            await self._session.execute(
                select(ListingModel)
                .where(ListingModel.tenant_id == tenant_id)
                .order_by(ListingModel.product_category)
                .execution_options(populate_existing=True)
            )
        ).scalars().all()
        return [_listing_to_domain(r) for r in rows]

    async def get_by_category(self, tenant_id: uuid.UUID, category: str) -> Listing | None:
        await reconcile_reserved(self._session)
        row = (
            await self._session.execute(
                select(ListingModel)
                .where(ListingModel.tenant_id == tenant_id, ListingModel.product_category == category)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        return _listing_to_domain(row) if row else None

    async def save(self, listing: Listing) -> None:
        row = await self._session.get(ListingModel, listing.id)
        if row is None:
            row = ListingModel(id=listing.id, tenant_id=listing.tenant_id)
            self._session.add(row)
        elif row.tenant_id != listing.tenant_id:
            raise CrossTenantViolationException()
        row.profile_id = listing.profile_id
        row.product_category = listing.product_category
        row.available_kg = listing.available_kg
        row.reserved_kg = listing.reserved_kg
        row.unit = listing.unit
        row.created_at = listing.created_at
        row.updated_at = listing.updated_at
        await self._session.flush()
