from __future__ import annotations

from fastapi import APIRouter, Depends

from perichain.api.dependencies.auth import require_permissions
from perichain.api.dependencies.container import IdentityUseCases, get_identity_use_cases
from perichain.api.v1.onboarding.schemas import (
    ContactRequest,
    DesignationRequest,
    OnboardingStatusResponse,
)
from perichain.application.ports.identity import AccessTokenClaims
from perichain.domain.identity.permissions import Permission

router = APIRouter(prefix="/onboarding", tags=["Onboarding"])


@router.get("/status", response_model=OnboardingStatusResponse)
async def onboarding_status(
    claims: AccessTokenClaims = Depends(require_permissions(Permission.ONBOARDING_SUBMIT)),
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> OnboardingStatusResponse:
    result = await use_cases.onboarding_status.execute(
        tenant_id=claims.tenant_id, user_id=claims.subject
    )
    return OnboardingStatusResponse.model_validate(result)


@router.post("/contact", response_model=OnboardingStatusResponse)
async def confirm_contact(
    payload: ContactRequest,
    claims: AccessTokenClaims = Depends(require_permissions(Permission.ONBOARDING_SUBMIT)),
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> OnboardingStatusResponse:
    """Step 2: confirm or replace the phone, then verify it with ``/auth/otp``."""
    result = await use_cases.confirm_contact.execute(
        tenant_id=claims.tenant_id, user_id=claims.subject, phone_number=payload.phone_number
    )
    return OnboardingStatusResponse.model_validate(result)


@router.post("/designation", response_model=OnboardingStatusResponse)
async def submit_designation(
    payload: DesignationRequest,
    claims: AccessTokenClaims = Depends(require_permissions(Permission.ONBOARDING_SUBMIT)),
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> OnboardingStatusResponse:
    """Step 3: send business details and evidence for admin review (3 submissions at most)."""
    result = await use_cases.submit_designation.execute(
        tenant_id=claims.tenant_id, user_id=claims.subject, **payload.model_dump()
    )
    return OnboardingStatusResponse.model_validate(result)
