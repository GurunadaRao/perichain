from __future__ import annotations

import itertools
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from perichain.domain.identity.models import User, UserRole, UserStatus
from perichain.domain.identity.value_objects import EmailAddress, HashedPassword, PhoneNumber

_phone_counter = itertools.count(1)


def unique_phone() -> str:
    """A fresh valid Indian mobile number (phones are unique per account)."""
    return f"+9198{next(_phone_counter):08d}"


async def approve_user_in_db(db_env: Any, email: str) -> None:
    """``approve_user`` for the PostgreSQL-backed app (``db_env``), written in system scope."""
    from perichain.infrastructure.database.engine import apply_rls_context
    from perichain.infrastructure.persistence.sqlalchemy_repositories import (
        SQLAlchemyUserRepository,
    )

    async with db_env.session_factory() as session:
        await apply_rls_context(session, tenant_id=None, scope="system")
        repository = SQLAlchemyUserRepository(session)
        user = await repository.get_by_email(EmailAddress(email))
        assert user is not None, f"no such user: {email}"
        user.verify_email()
        user.verify_phone()
        user.mark_kyc_verified()
        await repository.save(user)
        await session.commit()


ADMIN_EMAIL = "root@platform.example"
ADMIN_PASSWORD = "an-admin-passphrase-123"


async def provision_admin(services: Any) -> None:
    """Creates the platform admin on the in-memory wiring (what ``create-admin`` does)."""
    from perichain.application.identity.provision_admin import ProvisionPlatformAdminUseCase

    await ProvisionPlatformAdminUseCase(
        users=services.user_repository_factory(None),
        tenants=services.tenant_repository_factory(None),
        hasher=services.password_hasher,
        audit=services.audit_factory(None),
    ).execute(
        email=ADMIN_EMAIL, password=ADMIN_PASSWORD, full_name="Root Admin", phone_number=unique_phone()
    )


async def provision_admin_in_db(db_env: Any) -> None:
    from perichain.application.common.context import SCOPE_SYSTEM
    from perichain.application.identity.provision_admin import ProvisionPlatformAdminUseCase
    from perichain.infrastructure.database.engine import apply_rls_context
    from perichain.infrastructure.persistence.audit_sinks import SQLAlchemyAuditSink
    from perichain.infrastructure.persistence.sqlalchemy_repositories import (
        SQLAlchemyTenantRepository,
        SQLAlchemyUserRepository,
    )

    async with db_env.session_factory() as session:
        await apply_rls_context(session, tenant_id=None, scope=SCOPE_SYSTEM)
        await ProvisionPlatformAdminUseCase(
            users=SQLAlchemyUserRepository(session),
            tenants=SQLAlchemyTenantRepository(session),
            hasher=db_env.services.password_hasher,
            audit=SQLAlchemyAuditSink(session),
        ).execute(
            email=ADMIN_EMAIL,
            password=ADMIN_PASSWORD,
            full_name="Root Admin",
            phone_number=unique_phone(),
        )
        await session.commit()


def build_user(
    *,
    role: UserRole = UserRole.FARMER,
    tenant_id: uuid.UUID | None = None,
    email: str = "user@example.com",
    status: UserStatus = UserStatus.PENDING_VERIFICATION,
) -> User:
    return User(
        tenant_id=tenant_id or uuid.uuid4(),
        email=EmailAddress(email),
        hashed_password=HashedPassword("$argon2id$v=19$m=65536,t=3,p=2$fakesaltvalue$fakehashvalue1234567890"),
        full_name="Test User",
        phone_number=PhoneNumber("+919876543210"),
        country="IN",
        role=role,
        status=status,
    )


REGISTER_PAYLOAD = {
    "tenant_name": "Bhimavaram Farmers FPO",
    "full_name": "Rama Rao",
    "email": "rama@example.com",
    "password": "StrongPassword!234",
    "phone_number": "+919876543210",
    "country": "IN",
    "role": "FARMER",
}


def register_payload(**overrides: object) -> dict[str, object]:
    """Valid registration body. The phone is unique per call unless one is given."""
    return {**REGISTER_PAYLOAD, "phone_number": unique_phone(), **overrides}


async def approve_user(services: Any, email: str) -> None:
    """Stand-in for admin approval (Phase 1b): verified contacts and an ACTIVE account.

    Works on the in-memory wiring only; HTTP tests use it so business-route tests keep
    their meaning now that registration no longer yields an active user.
    """
    user = await services.user_repository_factory(None).get_by_email(EmailAddress(email))
    assert user is not None, f"no such user: {email}"
    user.verify_email()
    user.verify_phone()
    user.mark_kyc_verified()
    await services.user_repository_factory(None).save(user)


def future(minutes: int = 5) -> datetime:
    return datetime.now(UTC) + timedelta(minutes=minutes)
