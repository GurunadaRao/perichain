from __future__ import annotations

from perichain.application.identity.audit import record_audit_event
from perichain.application.identity.dto import RegisterUserCommand, RegisteredUser
from perichain.application.ports.identity import IAuditSink, IPasswordHasher
from perichain.application.ports.repositories import ITenantRepository, IUserRepository
from perichain.domain.common.events import AuditAction
from perichain.domain.common.exceptions import RegistrationRejectedException
from perichain.domain.identity.models import Tenant, User
from perichain.domain.identity.value_objects import EmailAddress, PhoneNumber


class RegisterUserUseCase:
    """Creates a tenant and its first verified-pending user.

    SRP: orchestrates registration only. All validation lives in domain value
    objects/entities; persistence is delegated to ports; no framework types appear.
    """

    def __init__(
        self,
        *,
        users: IUserRepository,
        tenants: ITenantRepository,
        hasher: IPasswordHasher,
        audit: IAuditSink,
    ) -> None:
        self._users = users
        self._tenants = tenants
        self._hasher = hasher
        self._audit = audit

    async def execute(self, command: RegisterUserCommand) -> RegisteredUser:
        # Domain value objects perform all input validation and normalization.
        email = EmailAddress(command.email)
        phone = PhoneNumber(command.phone_number)

        # Non-enumerable rejection: identical response for any collision.
        if await self._users.email_exists(email):
            raise RegistrationRejectedException()

        digest = self._hasher.hash(command.password)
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

        await self._tenants.save(tenant)
        await self._users.save(user)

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

        return RegisteredUser(
            user_id=user.id,
            tenant_id=tenant.id,
            email=str(user.email),
            full_name=user.full_name,
            role=user.role.value,
            status=user.status.value,
            verification_status=user.verification_status.value,
        )
