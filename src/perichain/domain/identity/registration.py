from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum

from perichain.domain.common.entity import BaseEntity
from perichain.domain.common.exceptions import OnboardingStepInvalidException

MAX_SUBMISSIONS = 3


class OnboardingStep(str, Enum):
    """Where a registrant is in onboarding. Tracks progress only: account state lives on
    ``User.status`` and ``User.verification_status`` (one vocabulary per fact)."""

    STEP1_DONE = "STEP1_DONE"
    EMAIL_VERIFIED = "EMAIL_VERIFIED"
    CONTACT_DONE = "CONTACT_DONE"
    PHONE_VERIFIED = "PHONE_VERIFIED"
    SUBMITTED = "SUBMITTED"
    APPROVED = "APPROVED"


_ORDER = tuple(OnboardingStep)


@dataclass(kw_only=True)
class RegistrationApplication(BaseEntity):
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    step: OnboardingStep = OnboardingStep.STEP1_DONE
    submission_count: int = 0
    rejection_reason: str | None = None

    def _touch(self, step: OnboardingStep) -> None:
        self.step = step
        self.updated_at = datetime.now(UTC)

    def sync_verification(self, *, email_verified: bool, phone_verified: bool) -> bool:
        """Advances over verifications already recorded on the user. Never moves backwards,
        never leaves SUBMITTED/APPROVED. Returns True when the step changed."""
        before = self.step
        if self.step is OnboardingStep.STEP1_DONE and email_verified:
            self._touch(OnboardingStep.EMAIL_VERIFIED)
        if self.step is OnboardingStep.CONTACT_DONE and phone_verified:
            self._touch(OnboardingStep.PHONE_VERIFIED)
        return self.step is not before

    def submit(self) -> None:
        """Step 3: send the business details for review (at most MAX_SUBMISSIONS times)."""
        if self.step is not OnboardingStep.PHONE_VERIFIED:
            raise OnboardingStepInvalidException(self.step.value, "designation")
        if self.submission_count >= MAX_SUBMISSIONS:
            raise OnboardingStepInvalidException(self.step.value, "designation (limit reached)")
        self.submission_count += 1
        self.rejection_reason = None
        self._touch(OnboardingStep.SUBMITTED)

    def approve(self) -> None:
        if self.step is not OnboardingStep.SUBMITTED:
            raise OnboardingStepInvalidException(self.step.value, "approve")
        self._touch(OnboardingStep.APPROVED)

    def reject(self, reason: str) -> None:
        """Back to PHONE_VERIFIED with a reason, so the user can fix and resubmit."""
        if self.step is not OnboardingStep.SUBMITTED:
            raise OnboardingStepInvalidException(self.step.value, "reject")
        self.rejection_reason = reason.strip()[:500]
        self._touch(OnboardingStep.PHONE_VERIFIED)

    def confirm_contact(self, *, phone_verified: bool) -> None:
        """Step 2: allowed once the email is verified and until the application is submitted.

        ``phone_verified`` is the user's flag after the caller applied any phone change
        (replacing the phone resets it), so an unchanged, already-verified phone keeps
        its progress.
        """
        position = _ORDER.index(self.step)
        if not _ORDER.index(OnboardingStep.EMAIL_VERIFIED) <= position < _ORDER.index(
            OnboardingStep.SUBMITTED
        ):
            raise OnboardingStepInvalidException(self.step.value, "contact")
        self._touch(OnboardingStep.PHONE_VERIFIED if phone_verified else OnboardingStep.CONTACT_DONE)
