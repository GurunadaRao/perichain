from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum

from perichain.domain.common.entity import BaseEntity
from perichain.domain.common.exceptions import (
    AccountSuspendedException,
    InvariantViolationException,
    UnverifiedAccountException,
)
from perichain.domain.identity.value_objects import EmailAddress, HashedPassword, PhoneNumber


class UserRole(str, Enum):
    PLATFORM_ADMIN = "PLATFORM_ADMIN"
    FARMER = "FARMER"
    MANUFACTURER = "MANUFACTURER"
    DISTRIBUTOR = "DISTRIBUTOR"
    RETAILER = "RETAILER"
    LOGISTICS_PROVIDER = "LOGISTICS_PROVIDER"
    AUDITOR = "AUDITOR"
    SYSTEM_SERVICE = "SYSTEM_SERVICE"


class UserStatus(str, Enum):
    PENDING_VERIFICATION = "PENDING_VERIFICATION"
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    DEACTIVATED = "DEACTIVATED"


class TenantStatus(str, Enum):
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    TRIAL = "TRIAL"


class UserVerificationStatus(str, Enum):
    PENDING = "PENDING"
    PHONE_VERIFIED = "PHONE_VERIFIED"
    KYC_VERIFIED = "KYC_VERIFIED"
    REJECTED = "REJECTED"


#: Deny-by-default self-registration. Privileged/internal roles are provisioned only
#: by a platform administrator through a separate, audited workflow.
SELF_REGISTRATION_ALLOWED_ROLES: frozenset[UserRole] = frozenset(
    {
        UserRole.FARMER,
        UserRole.MANUFACTURER,
        UserRole.DISTRIBUTOR,
        UserRole.RETAILER,
        UserRole.LOGISTICS_PROVIDER,
    }
)


@dataclass(kw_only=True)
class Tenant(BaseEntity):
    name: str
    status: TenantStatus = TenantStatus.ACTIVE
    settings: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise InvariantViolationException("Tenant name cannot be empty.")
        self.name = self.name.strip()

    def suspend(self) -> None:
        from perichain.domain.identity.state_machine import TenantStateMachine

        TenantStateMachine.validate_status(self.status, TenantStatus.SUSPENDED)
        self.status = TenantStatus.SUSPENDED
        self.updated_at = datetime.now(UTC)

    def activate(self) -> None:
        from perichain.domain.identity.state_machine import TenantStateMachine

        TenantStateMachine.validate_status(self.status, TenantStatus.ACTIVE)
        self.status = TenantStatus.ACTIVE
        self.updated_at = datetime.now(UTC)


@dataclass(kw_only=True)
class User(BaseEntity):
    tenant_id: uuid.UUID
    email: EmailAddress
    hashed_password: HashedPassword
    full_name: str
    phone_number: PhoneNumber
    country: str
    role: UserRole
    status: UserStatus = UserStatus.PENDING_VERIFICATION
    verification_status: UserVerificationStatus = UserVerificationStatus.PENDING
    is_email_verified: bool = False
    is_phone_verified: bool = False
    failed_login_attempts: int = 0
    locked_until: datetime | None = None

    def __post_init__(self) -> None:
        if not self.full_name.strip():
            raise InvariantViolationException("Full name cannot be empty.")
        if len(self.country.strip()) != 2:
            raise InvariantViolationException(
                "Country must be a 2-letter ISO 3166-1 alpha-2 code.",
                details=[{"field": "country", "issue": "Invalid country code."}],
            )
        self.full_name = self.full_name.strip()
        self.country = self.country.strip().upper()

    @classmethod
    def register(
        cls,
        *,
        tenant_id: uuid.UUID,
        email: EmailAddress,
        hashed_password: HashedPassword,
        full_name: str,
        phone_number: PhoneNumber,
        country: str,
        role: UserRole,
    ) -> User:
        """Factory enforcing the self-registration role allowlist (deny by default)."""
        if role not in SELF_REGISTRATION_ALLOWED_ROLES:
            raise InvariantViolationException(
                "This role cannot be self-registered.",
                details=[{"field": "role", "issue": "Role is not permitted for self-registration."}],
            )
        return cls(
            tenant_id=tenant_id,
            email=email,
            hashed_password=hashed_password,
            full_name=full_name,
            phone_number=phone_number,
            country=country,
            role=role,
        )

    def can_transact(self) -> bool:
        """FR-IDN-002: verified, active accounts only may participate in contracts."""
        return (
            self.status == UserStatus.ACTIVE
            and self.is_email_verified
            and self.is_phone_verified
            and self.verification_status
            in {UserVerificationStatus.PHONE_VERIFIED, UserVerificationStatus.KYC_VERIFIED}
        )

    def verify_email(self) -> None:
        self.is_email_verified = True

    def reset_phone_verification(self) -> None:
        self.is_phone_verified = False
        if self.verification_status == UserVerificationStatus.PHONE_VERIFIED:
            self.verification_status = UserVerificationStatus.PENDING
        self.updated_at = datetime.now(UTC)

    def change_phone(self, phone: PhoneNumber) -> None:
        """A different number is unverified until its own OTP succeeds."""
        if phone == self.phone_number:
            return
        self.phone_number = phone
        self.reset_phone_verification()

    def release_phone(self) -> None:
        """Gives up a number never verified. The column is required and unique, so it gets an
        unroutable stand-in (+999 is not an assigned country code)."""
        self.change_phone(PhoneNumber(f"+999{self.id.int % 10**11:011d}"))

    def verify_phone(self) -> None:
        self.is_phone_verified = True
        if self.verification_status == UserVerificationStatus.PENDING:
            self.verification_status = UserVerificationStatus.PHONE_VERIFIED

    def mark_kyc_verified(self) -> None:
        from perichain.domain.identity.state_machine import UserStateMachine

        UserStateMachine.validate_verification(
            self.verification_status, UserVerificationStatus.KYC_VERIFIED
        )
        self.verification_status = UserVerificationStatus.KYC_VERIFIED
        self.activate()

    def reject_verification(self) -> None:
        from perichain.domain.identity.state_machine import UserStateMachine

        UserStateMachine.validate_verification(
            self.verification_status, UserVerificationStatus.REJECTED
        )
        self.verification_status = UserVerificationStatus.REJECTED
        # A rejected identity must not retain an authenticated session.
        self.suspend()

    def activate(self) -> None:
        from perichain.domain.identity.state_machine import UserStateMachine

        UserStateMachine.validate_status(self.status, UserStatus.ACTIVE)
        self.status = UserStatus.ACTIVE
        self.updated_at = datetime.now(UTC)

    def suspend(self) -> None:
        from perichain.domain.identity.state_machine import UserStateMachine

        UserStateMachine.validate_status(self.status, UserStatus.SUSPENDED)
        self.status = UserStatus.SUSPENDED
        self.updated_at = datetime.now(UTC)

    def deactivate(self) -> None:
        from perichain.domain.identity.state_machine import UserStateMachine

        UserStateMachine.validate_status(self.status, UserStatus.DEACTIVATED)
        self.status = UserStatus.DEACTIVATED
        self.updated_at = datetime.now(UTC)

    def ensure_can_authenticate(self, now: datetime | None = None) -> None:
        """Guard invoked by the authentication use case before token issuance."""
        if self.status == UserStatus.SUSPENDED:
            raise AccountSuspendedException()
        if self.status == UserStatus.DEACTIVATED:
            raise UnverifiedAccountException()
        if self.verification_status == UserVerificationStatus.REJECTED:
            raise UnverifiedAccountException()
        if self.locked_until and self.locked_until > (now or datetime.now(UTC)):
            raise AccountSuspendedException()

    def record_failed_login(self, max_attempts: int, lock_minutes: int, now: datetime | None = None) -> None:
        current = now or datetime.now(UTC)
        self.failed_login_attempts += 1
        if self.failed_login_attempts >= max_attempts:
            self.locked_until = current + timedelta(minutes=lock_minutes)
            self.failed_login_attempts = 0

    def record_successful_login(self) -> None:
        self.failed_login_attempts = 0
        self.locked_until = None
        self.updated_at = datetime.now(UTC)
