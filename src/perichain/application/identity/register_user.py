from __future__ import annotations

from datetime import UTC, datetime, timedelta

from perichain.application.identity.audit import record_audit_event
from perichain.application.identity.dto import RegisteredUser, RegisterUserCommand
from perichain.application.ports.identity import IAuditSink, IPasswordHasher
from perichain.application.ports.repositories import (
    IRegistrationApplicationRepository,
    ITenantRepository,
    IUserRepository,
)
from perichain.domain.common.events import AuditAction
from perichain.domain.identity.models import Tenant, User
from perichain.domain.identity.registration import RegistrationApplication
from perichain.domain.identity.value_objects import EmailAddress, PhoneNumber

# How long an unverified registration holds its phone number against a new one.
PHONE_CLAIM_TTL = timedelta(hours=24)


class RegisterUserUseCase:
    """Creates a tenant, its first user (pending approval) and the onboarding application.

    SRP: orchestrates registration only. All validation lives in domain value
    objects/entities; persistence is delegated to ports; no framework types appear.

    Enumeration parity: a taken email or phone returns exactly what success returns
    (same status, same body shape) and runs the same code path, including the password
    hash. Nothing is stored and nothing is sent to a contact that already belongs to
    another account. The legitimate owner uses login or OTP resend instead.
    """

    def __init__(
        self,
        *,
        users: IUserRepository,
        tenants: ITenantRepository,
        applications: IRegistrationApplicationRepository,
        hasher: IPasswordHasher,
        audit: IAuditSink,
    ) -> None:
        self._users = users
        self._tenants = tenants
        self._applications = applications
        self._hasher = hasher
        self._audit = audit

    async def execute(self, command: RegisterUserCommand) -> RegisteredUser:
        # Domain value objects perform all input validation and normalization.
        email = EmailAddress(command.email)
        phone = PhoneNumber(command.phone_number)

        # Hash before any existence check so a taken contact costs the same CPU time as
        # a new one. The digest is discarded when nothing is created.
        digest = await self._hasher.ahash(command.password)

        # Built before the collision check so invalid input (for example a role that
        # cannot self-register) fails identically whether or not the contact is taken.
        tenant = Tenant(name=command.tenant_name)
        user = User.register(
            tenant_id=tenant.id,
            email=email,
            hashed_password=digest,
            full_name=command.full_name,
            phone_number=phone,
            country=command.country,
            role=command.role,
        )
        result = RegisteredUser(
            user_id=user.id,
            tenant_id=tenant.id,
            email=str(user.email),
            full_name=user.full_name,
            role=user.role.value,
            status=user.status.value,
            verification_status=user.verification_status.value,
        )

        if await self._users.email_exists(email):
            return result  # identical to success; ids are fresh and refer to nothing
        await self._release_stale_claim(phone)
        if await self._users.phone_exists(phone):
            return result

        await self._tenants.save(tenant)
        await self._users.save(user)
        application = RegistrationApplication(tenant_id=tenant.id, user_id=user.id)
        await self._applications.save(application)

        await record_audit_event(
            self._audit,
            tenant_id=tenant.id,
            actor_user_id=user.id,
            action=AuditAction.TENANT_CREATED,
            entity_type="Tenant",
            entity_id=tenant.id,
        )
        await record_audit_event(
            self._audit,
            tenant_id=tenant.id,
            actor_user_id=user.id,
            action=AuditAction.USER_REGISTERED,
            entity_type="User",
            entity_id=user.id,
            payload={"role": user.role.value, "country": user.country},
        )
        await record_audit_event(
            self._audit,
            tenant_id=tenant.id,
            actor_user_id=user.id,
            action=AuditAction.ONBOARDING_STEP_COMPLETED,
            entity_type="RegistrationApplication",
            entity_id=application.id,
            payload={"step": application.step.value},
        )
        return result

    async def _release_stale_claim(self, phone: PhoneNumber) -> None:
        cutoff = datetime.now(UTC) - PHONE_CLAIM_TTL
        holder = await self._users.stale_phone_claim(phone, created_before=cutoff)
        if holder is None:
            return
        holder.release_phone()
        await self._users.save(holder)
        await record_audit_event(
            self._audit,
            tenant_id=holder.tenant_id,
            actor_user_id=holder.id,
            action=AuditAction.PHONE_RELEASED,
            entity_type="User",
            entity_id=holder.id,
        )
