from __future__ import annotations

from perichain.application.identity.audit import record_audit_event
from perichain.application.ports.identity import IAuditSink, IPasswordHasher
from perichain.application.ports.repositories import ITenantRepository, IUserRepository
from perichain.domain.common.events import AuditAction
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.identity.models import Tenant, User, UserRole
from perichain.domain.identity.value_objects import EmailAddress, PhoneNumber

MIN_ADMIN_PASSWORD_LENGTH = 12


class ProvisionPlatformAdminUseCase:
    """Creates the platform tenant and a PLATFORM_ADMIN user (operator action only).

    ``User.register`` refuses privileged roles on purpose, so this is the single
    sanctioned way to mint an admin. It is reachable from the CLI, never from HTTP.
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

    async def execute(
        self,
        *,
        email: str,
        password: str,
        full_name: str,
        phone_number: str,
        country: str = "IN",
        tenant_name: str = "Platform Operations",
    ) -> User:
        if len(password) < MIN_ADMIN_PASSWORD_LENGTH:
            raise InvariantViolationException(
                f"Admin password must be at least {MIN_ADMIN_PASSWORD_LENGTH} characters.",
                details=[{"field": "password", "issue": "Too short."}],
            )
        address = EmailAddress(email)
        phone = PhoneNumber(phone_number)
        if await self._users.email_exists(address):
            # Operator-facing path: a clear message is fine (no enumeration concern).
            raise InvariantViolationException("An account with this email already exists.")

        tenant = Tenant(name=tenant_name)
        admin = User(
            tenant_id=tenant.id,
            email=address,
            hashed_password=await self._hasher.ahash(password),
            full_name=full_name,
            phone_number=phone,
            country=country,
            role=UserRole.PLATFORM_ADMIN,
        )
        admin.verify_email()
        admin.verify_phone()
        admin.mark_kyc_verified()  # also activates the account

        await self._tenants.save(tenant)
        await self._users.save(admin)
        await record_audit_event(
            self._audit,
            tenant_id=tenant.id,
            actor_user_id=admin.id,
            action=AuditAction.TENANT_CREATED,
            entity_type="Tenant",
            entity_id=tenant.id,
        )
        await record_audit_event(
            self._audit,
            tenant_id=tenant.id,
            actor_user_id=admin.id,
            action=AuditAction.USER_REGISTERED,
            entity_type="User",
            entity_id=admin.id,
            payload={"role": admin.role.value, "provisioned_by": "cli"},
        )
        return admin
