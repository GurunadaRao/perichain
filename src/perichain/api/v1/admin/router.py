from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query

from perichain.api.dependencies.auth import require_permissions
from perichain.api.dependencies.container import IdentityUseCases, get_identity_use_cases
from perichain.api.v1.admin.schemas import (
    RegistrationReviewListResponse,
    RegistrationReviewResponse,
    RejectRequest,
)
from perichain.application.ports.identity import AccessTokenClaims
from perichain.domain.identity.permissions import Permission

router = APIRouter(prefix="/admin", tags=["Platform administration"])

_REVIEW = Depends(require_permissions(Permission.REGISTRATION_REVIEW))


@router.get("/registrations", response_model=RegistrationReviewListResponse)
async def list_registrations(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _admin: AccessTokenClaims = _REVIEW,
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> RegistrationReviewListResponse:
    """Submitted applications awaiting a decision, oldest first."""
    result = await use_cases.list_registrations.execute(page=page, page_size=page_size)
    return RegistrationReviewListResponse.model_validate(result)


@router.post("/registrations/{application_id}/approve", response_model=RegistrationReviewResponse)
async def approve_registration(
    application_id: uuid.UUID,
    admin: AccessTokenClaims = _REVIEW,
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> RegistrationReviewResponse:
    result = await use_cases.approve_registration.execute(
        application_id=application_id, admin_id=admin.subject
    )
    return RegistrationReviewResponse.model_validate(result)


@router.post("/registrations/{application_id}/reject", response_model=RegistrationReviewResponse)
async def reject_registration(
    application_id: uuid.UUID,
    payload: RejectRequest,
    admin: AccessTokenClaims = _REVIEW,
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> RegistrationReviewResponse:
    result = await use_cases.reject_registration.execute(
        application_id=application_id, admin_id=admin.subject, reason=payload.reason
    )
    return RegistrationReviewResponse.model_validate(result)
