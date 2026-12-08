from __future__ import annotations

import uuid
from typing import Any


class DomainException(Exception):
    """Base domain exception for all domain invariant and business rule violations.

    ``details`` must contain only redacted, machine-readable primitives. Never place
    passwords, OTP codes, tokens, or PII here: these values reach API error payloads
    and structured logs.
    """

    def __init__(self, message: str, code: str = "DOMAIN_ERROR", details: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details or []


class EntityNotFoundException(DomainException):
    """Raised when an entity cannot be found within the authenticated tenant scope."""

    def __init__(self, entity_name: str, entity_id: Any) -> None:
        super().__init__(
            message=f"{entity_name} was not found.",
            code="ENTITY_NOT_FOUND",
            details=[{"field": "id", "issue": f"{entity_name} was not found."}],
        )


class InvalidStateTransitionException(DomainException):
    """Raised when an illegal state machine transition is attempted."""

    def __init__(self, entity_name: str, current_state: str, attempted_state: str) -> None:
        super().__init__(
            message=f"Cannot transition {entity_name} from state '{current_state}' to '{attempted_state}'.",
            code="INVALID_STATE_TRANSITION",
            details=[
                {
                    "field": "state",
                    "issue": f"Transition from '{current_state}' to '{attempted_state}' is not permitted.",
                }
            ],
        )


class InvariantViolationException(DomainException):
    """Raised when a domain rule or invariant is breached."""

    def __init__(
        self, message: str, code: str = "INVARIANT_VIOLATION", details: list[dict[str, Any]] | None = None
    ) -> None:
        super().__init__(message=message, code=code, details=details)


class InsufficientStockException(DomainException):
    """The seller's listing cannot cover the contract quantity."""

    def __init__(self) -> None:
        super().__init__(
            message="The listing does not have enough free stock for this contract.",
            code="INSUFFICIENT_STOCK",
        )


class CrossTenantViolationException(DomainException):
    """Raised when a cross-tenant data leak or unauthorized tenant access is attempted."""

    def __init__(self) -> None:
        super().__init__(
            message="Cross-tenant access is strictly prohibited.",
            code="CROSS_TENANT_VIOLATION",
            details=[{"field": "tenant_id", "issue": "Resource is outside the authenticated tenant."}],
        )


# ---------------------------------------------------------------------------
# Identity & access exceptions (Phase 1, FR-IDN-001 .. FR-IDN-006)
# ---------------------------------------------------------------------------


class AuthenticationException(DomainException):
    """Base class for all authentication failures (mapped to HTTP 401)."""

    def __init__(
        self, message: str = "Authentication failed.", code: str = "AUTHENTICATION_FAILED"
    ) -> None:
        super().__init__(message=message, code=code)


class InvalidCredentialsException(AuthenticationException):
    """Generic credential failure — deliberately non-enumerable."""

    def __init__(self) -> None:
        super().__init__(
            message="Invalid credentials or account state.",
            code="INVALID_CREDENTIALS",
        )


class TokenExpiredException(AuthenticationException):
    def __init__(self) -> None:
        super().__init__(message="Authentication token has expired.", code="TOKEN_EXPIRED")


class TokenRevokedException(AuthenticationException):
    def __init__(self) -> None:
        super().__init__(message="Authentication token has been revoked.", code="TOKEN_REVOKED")


class LoginLockedException(DomainException):
    """Too many failed logins for this account/client. Applies identically to unknown
    emails, so it never reveals whether an account exists."""

    def __init__(self) -> None:
        super().__init__(
            message="Too many failed sign-in attempts. Try again later.",
            code="LOGIN_TEMPORARILY_LOCKED",
        )


class AuthBackendUnavailableException(DomainException):
    """Session/revocation store unreachable. Authentication fails closed (HTTP 503)."""

    def __init__(self) -> None:
        super().__init__(
            message="Authentication is temporarily unavailable.",
            code="AUTH_BACKEND_UNAVAILABLE",
        )


class OTPDeliveryFailedException(DomainException):
    """The SMS or email provider did not take the message (HTTP 503)."""

    def __init__(self) -> None:
        super().__init__(
            message="We could not send the code. Try again shortly.",
            code="OTP_DELIVERY_FAILED",
        )


class UnverifiedAccountException(DomainException):
    def __init__(self) -> None:
        super().__init__(
            message="Account verification is required before this operation.",
            code="ACCOUNT_UNVERIFIED",
        )


class AccountSuspendedException(DomainException):
    def __init__(self) -> None:
        super().__init__(message="Account is suspended.", code="ACCOUNT_SUSPENDED")


class RegistrationRejectedException(DomainException):
    """Non-enumerable registration failure — never reveals which field collided."""

    def __init__(self) -> None:
        super().__init__(
            message="Registration could not be completed with the supplied details.",
            code="REGISTRATION_REJECTED",
        )


class OnboardingStepInvalidException(DomainException):
    """An onboarding action was attempted out of order (HTTP 409)."""

    def __init__(self, current_step: str, attempted: str) -> None:
        super().__init__(
            message=f"Onboarding step '{attempted}' is not available at '{current_step}'.",
            code="ONBOARDING_STEP_INVALID",
            details=[{"field": "step", "issue": f"Complete the earlier steps before '{attempted}'."}],
        )


class InvalidOTPException(DomainException):
    def __init__(self, attempts_remaining: int) -> None:
        super().__init__(
            message="The verification code is invalid.",
            code="INVALID_OTP",
            details=[{"field": "code", "issue": "Invalid verification code."}],
        )
        self.attempts_remaining = attempts_remaining


class OTPChallengeExpiredException(DomainException):
    def __init__(self) -> None:
        super().__init__(message="Verification code has expired.", code="OTP_EXPIRED")


class OTPChallengeLockedException(DomainException):
    def __init__(self) -> None:
        super().__init__(message="Too many failed attempts. Request a new code.", code="OTP_CHALLENGE_LOCKED")


# ---------------------------------------------------------------------------
# Telemetry exceptions (FR-TLM-001 .. FR-TLM-005)
# ---------------------------------------------------------------------------

class DuplicateEventRejection(DomainException):
    """Raised when a duplicate telemetry event is rejected per FR-TLM-002.

    The API layer must return 200 OK without re-persisting or re-triggering
    alerts. This is not an error — it is the expected idempotent behaviour.
    """

    def __init__(self) -> None:
        super().__init__(
            message="This event has already been processed.",
            code="DUPLICATE_EVENT",
            details=[],
        )


class InvalidSensorReading(DomainException):
    """Raised when a telemetry reading contains values outside plausible sensor ranges."""

    def __init__(self, field: str, issue: str, value: float | None = None) -> None:
        details: list[dict[str, str]] = [{"field": field, "issue": issue}]
        if value is not None:
            details[0]["value"] = f"{value}"
        super().__init__(
            message=f"Invalid sensor reading: {field} — {issue}.",
            code="INVALID_SENSOR_READING",
            details=details,
        )


class ExcursionDetectionFailed(DomainException):
    """Raised when excursion detection cannot be completed (e.g., contract not found)."""

    def __init__(self, reason: str) -> None:
        super().__init__(
            message=f"Excursion detection failed: {reason}.",
            code="EXCURRION_DETECTION_FAILED",
            details=[{"field": "reason", "issue": reason}],
        )


class InvalidTelemetryEvent(DomainException):
    """Raised when a telemetry event fails domain validation."""

    def __init__(self, field: str, issue: str) -> None:
        super().__init__(
            message=f"Invalid telemetry event: {field} — {issue}.",
            code="INVALID_TELEMETRY_EVENT",
            details=[{"field": field, "issue": issue}],
        )


class TelemetryRateLimitExceeded(DomainException):
    """Raised when a tenant exceeds the per-minute telemetry ingestion rate limit."""

    def __init__(self, tenant_id: uuid.UUID, limit_per_minute: int) -> None:
        super().__init__(
            message=f"Telemetry rate limit exceeded for tenant {tenant_id}. "
            f"Maximum {limit_per_minute} events per minute.",
            code="TELEMETRY_RATE_LIMIT_EXCEEDED",
            details=[
                {"field": "tenant_id", "issue": f"Tenant {tenant_id} exceeded rate limit"},
                {"field": "limit_per_minute", "issue": f"{limit_per_minute} events/minute limit"},
            ],
        )


class PermissionDeniedException(DomainException):
    def __init__(
        self, required_role: str | None = None, required_permission: str | None = None
    ) -> None:
        requirement = required_permission or required_role
        field = "permission" if required_permission else "role"
        details = [{"field": field, "issue": "Insufficient privileges."}] if requirement else []
        super().__init__(message="Permission denied.", code="PERMISSION_DENIED", details=details)
