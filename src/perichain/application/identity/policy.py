from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class IdentityPolicy:
    """Security policy injected into use cases.

    Defined in the application layer so use cases never import infrastructure
    configuration. The composition root maps environment settings into this value.
    """

    otp_code_length: int
    otp_ttl_seconds: int
    otp_max_attempts: int
    otp_resend_cooldown_seconds: int
    otp_max_resends_per_window: int
    otp_resend_window_seconds: int
    login_max_attempts: int
    login_lock_minutes: int
