from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import TypeVar

from perichain.domain.common.exceptions import InvalidStateTransitionException
from perichain.domain.identity.models import TenantStatus, UserStatus, UserVerificationStatus

_StateT = TypeVar("_StateT", bound=Enum)

# Self-transitions are permitted for idempotent administrative operations
# (activate/suspend repeated by retries) but every other move must be declared.
VALID_USER_STATUS_TRANSITIONS: Mapping[UserStatus, frozenset[UserStatus]] = {
    UserStatus.PENDING_VERIFICATION: frozenset(
        {UserStatus.PENDING_VERIFICATION, UserStatus.ACTIVE, UserStatus.SUSPENDED, UserStatus.DEACTIVATED}
    ),
    UserStatus.ACTIVE: frozenset({UserStatus.ACTIVE, UserStatus.SUSPENDED, UserStatus.DEACTIVATED}),
    UserStatus.SUSPENDED: frozenset({UserStatus.SUSPENDED, UserStatus.ACTIVE, UserStatus.DEACTIVATED}),
    UserStatus.DEACTIVATED: frozenset({UserStatus.DEACTIVATED, UserStatus.ACTIVE}),
}

VALID_TENANT_STATUS_TRANSITIONS: Mapping[TenantStatus, frozenset[TenantStatus]] = {
    TenantStatus.TRIAL: frozenset({TenantStatus.TRIAL, TenantStatus.ACTIVE, TenantStatus.SUSPENDED}),
    TenantStatus.ACTIVE: frozenset({TenantStatus.ACTIVE, TenantStatus.SUSPENDED}),
    TenantStatus.SUSPENDED: frozenset({TenantStatus.SUSPENDED, TenantStatus.ACTIVE}),
}

VALID_VERIFICATION_TRANSITIONS: Mapping[
    UserVerificationStatus, frozenset[UserVerificationStatus]
] = {
    UserVerificationStatus.PENDING: frozenset(
        {
            UserVerificationStatus.PENDING,
            UserVerificationStatus.PHONE_VERIFIED,
            UserVerificationStatus.KYC_VERIFIED,
            UserVerificationStatus.REJECTED,
        }
    ),
    UserVerificationStatus.PHONE_VERIFIED: frozenset(
        {
            UserVerificationStatus.PHONE_VERIFIED,
            UserVerificationStatus.KYC_VERIFIED,
            UserVerificationStatus.REJECTED,
        }
    ),
    UserVerificationStatus.KYC_VERIFIED: frozenset(
        {UserVerificationStatus.KYC_VERIFIED, UserVerificationStatus.REJECTED}
    ),
    UserVerificationStatus.REJECTED: frozenset(
        {UserVerificationStatus.REJECTED, UserVerificationStatus.PENDING}
    ),
}


def _validate(
    *,
    entity_name: str,
    current: _StateT,
    attempted: _StateT,
    transitions: Mapping[_StateT, frozenset[_StateT]],
) -> None:
    if attempted not in transitions.get(current, frozenset()):
        raise InvalidStateTransitionException(entity_name, current.value, attempted.value)


class UserStateMachine:
    """Deterministic lifecycle guard for users (no framework or persistence deps)."""

    @staticmethod
    def validate_status(current: UserStatus, attempted: UserStatus) -> None:
        _validate(
            entity_name="User",
            current=current,
            attempted=attempted,
            transitions=VALID_USER_STATUS_TRANSITIONS,
        )

    @staticmethod
    def validate_verification(
        current: UserVerificationStatus, attempted: UserVerificationStatus
    ) -> None:
        _validate(
            entity_name="UserVerification",
            current=current,
            attempted=attempted,
            transitions=VALID_VERIFICATION_TRANSITIONS,
        )


class TenantStateMachine:
    """Deterministic lifecycle guard for tenants."""

    @staticmethod
    def validate_status(current: TenantStatus, attempted: TenantStatus) -> None:
        _validate(
            entity_name="Tenant",
            current=current,
            attempted=attempted,
            transitions=VALID_TENANT_STATUS_TRANSITIONS,
        )
