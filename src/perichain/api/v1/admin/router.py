from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Response, status

from perichain.api.dependencies.auth import require_permissions
from perichain.api.dependencies.container import (
    ContractUseCases,
    IdentityUseCases,
    RegistryUseCases,
    get_contract_use_cases,
    get_identity_use_cases,
    get_registry_use_cases,
    get_worker_store,
)
from perichain.api.v1.admin.schemas import (
    BusinessStatusResponse,
    DeadEmailResponse,
    DisputeResponse,
    RegistrationReviewListResponse,
    RegistrationReviewResponse,
    RejectRequest,
    ResolveDisputeRequest,
    ResolveDisputeResponse,
    WorkerStatusResponse,
)
from perichain.application.ports.identity import AccessTokenClaims
from perichain.domain.common.exceptions import EntityNotFoundException
from perichain.domain.contracts.state_machine import ContractState
from perichain.domain.identity.permissions import Permission
from perichain.infrastructure.persistence.sqlalchemy_worker import SQLAlchemyWorkerStore

router = APIRouter(prefix="/admin", tags=["Platform administration"])

_REVIEW = Depends(require_permissions(Permission.REGISTRATION_REVIEW))
_DISPUTES = Depends(require_permissions(Permission.DISPUTE_RESOLVE))
_WORKER = Depends(require_permissions(Permission.WORKER_MANAGE))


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


@router.get("/disputes", response_model=list[DisputeResponse])
async def list_disputes(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: AccessTokenClaims = _DISPUTES,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> list[DisputeResponse]:
    """Open disputes, oldest first."""
    results = await use_cases.disputes.execute(limit=limit, offset=offset)
    return [DisputeResponse.model_validate(item) for item in results]


@router.post("/disputes/{contract_id}/resolve", response_model=ResolveDisputeResponse)
async def resolve_dispute(
    contract_id: uuid.UUID,
    payload: ResolveDisputeRequest,
    admin: AccessTokenClaims = _DISPUTES,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ResolveDisputeResponse:
    state = await use_cases.resolve.execute(
        admin_tenant_id=admin.tenant_id,
        admin_user_id=admin.subject,
        contract_id=contract_id,
        outcome=ContractState(payload.outcome),
        note=payload.note,
    )
    return ResolveDisputeResponse(id=contract_id, state=state.value)


@router.post("/businesses/{tenant_id}/suspend", response_model=BusinessStatusResponse)
async def suspend_business(
    tenant_id: uuid.UUID,
    payload: RejectRequest,
    admin: AccessTokenClaims = _REVIEW,
    use_cases: RegistryUseCases = Depends(get_registry_use_cases),
) -> BusinessStatusResponse:
    """Remove a business from search and new contracts."""
    profile = await use_cases.set_suspension.execute(
        tenant_id=tenant_id, admin_id=admin.subject, suspend=True, reason=payload.reason
    )
    return BusinessStatusResponse(tenant_id=tenant_id, status=profile.status.value)


@router.post("/businesses/{tenant_id}/reinstate", response_model=BusinessStatusResponse)
async def reinstate_business(
    tenant_id: uuid.UUID,
    payload: RejectRequest,
    admin: AccessTokenClaims = _REVIEW,
    use_cases: RegistryUseCases = Depends(get_registry_use_cases),
) -> BusinessStatusResponse:
    """Lift a suspension."""
    profile = await use_cases.set_suspension.execute(
        tenant_id=tenant_id, admin_id=admin.subject, suspend=False, reason=payload.reason
    )
    return BusinessStatusResponse(tenant_id=tenant_id, status=profile.status.value)


@router.get("/worker", response_model=WorkerStatusResponse)
async def worker_status(
    _admin: AccessTokenClaims = _WORKER,
    store: SQLAlchemyWorkerStore = Depends(get_worker_store),
) -> WorkerStatusResponse:
    """When the worker last ran, what it did, and the email backlog. An old heartbeat is the alert."""
    beat = await store.heartbeat()
    return WorkerStatusResponse(
        heartbeat_age_seconds=beat[0] if beat else None,
        last_tick=beat[1] if beat else {},
        outbox=await store.outbox_counts(),
    )


@router.get("/notifications/dead", response_model=list[DeadEmailResponse])
async def dead_emails(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: AccessTokenClaims = _WORKER,
    store: SQLAlchemyWorkerStore = Depends(get_worker_store),
) -> list[DeadEmailResponse]:
    """Emails that failed every retry."""
    return [DeadEmailResponse.model_validate(dict(r)) for r in await store.dead_emails(limit=limit, offset=offset)]


@router.post("/notifications/dead/{email_id}/requeue", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def requeue_email(
    email_id: uuid.UUID,
    _admin: AccessTokenClaims = _WORKER,
    store: SQLAlchemyWorkerStore = Depends(get_worker_store),
) -> Response:
    if not await store.requeue(email_id):
        raise EntityNotFoundException("Dead email", str(email_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
