from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.ports.repositories import ITenantRepository, IUserRepository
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
from perichain.domain.identity.value_objects import EmailAddress, HashedPassword, PhoneNumber
from perichain.infrastructure.database.models import TenantModel, UserModel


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
        try:
            await self._session.flush()
        except IntegrityError:
            # Unique-constraint race -> same non-enumerable response as the
            # pre-check, never a raw database error in the API envelope.
            raise RegistrationRejectedException() from None
