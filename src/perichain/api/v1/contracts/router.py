from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query

from perichain.api.dependencies.auth import require_permissions
from perichain.api.dependencies.container import ContractUseCases, get_contract_use_cases
from perichain.api.v1.contracts.schemas import (
    ActionRequest,
    AmendmentRequest,
    ComplianceResponse,
    ContractEventListResponse,
    ContractPageResponse,
    ContractResponse,
    CounterRequest,
    CreateContractRequest,
    DisputeRequest,
    VersionResponse,
)
from perichain.api.v1.shipments.settle import settle_lapsed_deliveries
from perichain.application.contracts.dto import (
    ContractActionCommand,
    ContractTermsCommand,
    CreateContractCommand,
)
from perichain.application.ports.identity import AccessTokenClaims
from perichain.domain.contracts.state_machine import ContractState
from perichain.domain.identity.permissions import Permission

router = APIRouter(prefix="/contracts", tags=["Contracts"])

_READ = Depends(require_permissions(Permission.CONTRACTS_READ))
_WRITE = Depends(require_permissions(Permission.CONTRACTS_WRITE))
# Deliveries past the inspection window are accepted before anything reads or disputes.
_SETTLE = [Depends(settle_lapsed_deliveries)]


def _action(payload: ActionRequest | None) -> ContractActionCommand:
    body = payload or ActionRequest()
    return ContractActionCommand(listing_id=body.listing_id, reason=body.reason)


@router.post("", response_model=ContractResponse, status_code=201)
async def create_contract(
    payload: CreateContractRequest,
    claims: AccessTokenClaims = _WRITE,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractResponse:
    """Draft a contract with a business found through search. ``my_role`` is what you are in it."""
    result = await use_cases.create.execute(
        tenant_id=claims.tenant_id,
        actor_user_id=claims.subject,
        command=CreateContractCommand(
            my_role=payload.my_role,
            counterparty_profile_id=payload.counterparty_profile_id,
            terms=ContractTermsCommand(**payload.terms.model_dump()),
        ),
    )
    return ContractResponse.model_validate(result)


@router.get("", response_model=ContractPageResponse, dependencies=_SETTLE)
async def list_contracts(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    state: ContractState | None = None,
    claims: AccessTokenClaims = _READ,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractPageResponse:
    page = await use_cases.list.execute(tenant_id=claims.tenant_id, limit=limit, offset=offset, state=state)
    return ContractPageResponse.model_validate(page)


@router.get("/{contract_id}", response_model=ContractResponse, dependencies=_SETTLE)
async def get_contract(
    contract_id: uuid.UUID,
    claims: AccessTokenClaims = _READ,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractResponse:
    return ContractResponse.model_validate(
        await use_cases.get.execute(tenant_id=claims.tenant_id, contract_id=contract_id)
    )


@router.get("/{contract_id}/events", response_model=ContractEventListResponse)
async def contract_events(
    contract_id: uuid.UUID,
    claims: AccessTokenClaims = _READ,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractEventListResponse:
    """The contract's history, in order, as either party sees it."""
    return ContractEventListResponse.model_validate(
        await use_cases.events.execute(tenant_id=claims.tenant_id, contract_id=contract_id)
    )


@router.post("/{contract_id}/offer", response_model=ContractResponse)
async def offer_contract(
    contract_id: uuid.UUID,
    payload: ActionRequest | None = None,
    claims: AccessTokenClaims = _WRITE,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractResponse:
    """The party that started the contract sends it. A seller names the listing to reserve."""
    result = await use_cases.offer.execute(
        tenant_id=claims.tenant_id,
        actor_user_id=claims.subject,
        contract_id=contract_id,
        command=_action(payload),
    )
    return ContractResponse.model_validate(result)


@router.post("/{contract_id}/accept", response_model=ContractResponse)
async def accept_contract(
    contract_id: uuid.UUID,
    payload: ActionRequest | None = None,
    claims: AccessTokenClaims = _WRITE,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractResponse:
    """The other party signs. A seller accepting a buyer's offer names the listing to reserve."""
    result = await use_cases.accept.execute(
        tenant_id=claims.tenant_id,
        actor_user_id=claims.subject,
        contract_id=contract_id,
        command=_action(payload),
    )
    return ContractResponse.model_validate(result)


@router.post("/{contract_id}/reject", response_model=ContractResponse)
async def reject_contract(
    contract_id: uuid.UUID,
    payload: ActionRequest | None = None,
    claims: AccessTokenClaims = _WRITE,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractResponse:
    """The other party declines an offer; any reserved stock is released."""
    result = await use_cases.reject.execute(
        tenant_id=claims.tenant_id,
        actor_user_id=claims.subject,
        contract_id=contract_id,
        command=_action(payload),
    )
    return ContractResponse.model_validate(result)


@router.post("/{contract_id}/cancel", response_model=ContractResponse)
async def cancel_contract(
    contract_id: uuid.UUID,
    payload: ActionRequest | None = None,
    claims: AccessTokenClaims = _WRITE,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractResponse:
    """Either party, while the contract is a draft, offered or accepted."""
    result = await use_cases.cancel.execute(
        tenant_id=claims.tenant_id,
        actor_user_id=claims.subject,
        contract_id=contract_id,
        command=_action(payload),
    )
    return ContractResponse.model_validate(result)


@router.post("/{contract_id}/counter", response_model=ContractResponse)
async def counter_contract(
    contract_id: uuid.UUID,
    payload: CounterRequest,
    claims: AccessTokenClaims = _WRITE,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractResponse:
    """Answer the version on the table with new terms (at most 5 versions)."""
    result = await use_cases.counter.execute(
        tenant_id=claims.tenant_id,
        actor_user_id=claims.subject,
        contract_id=contract_id,
        terms=ContractTermsCommand(**payload.terms.model_dump()),
        command=ContractActionCommand(listing_id=payload.listing_id, reason=payload.reason),
    )
    return ContractResponse.model_validate(result)


@router.get("/{contract_id}/versions", response_model=list[VersionResponse])
async def contract_versions(
    contract_id: uuid.UUID,
    claims: AccessTokenClaims = _READ,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> list[VersionResponse]:
    """Every version of the terms, oldest first."""
    versions = await use_cases.versions.execute(tenant_id=claims.tenant_id, contract_id=contract_id)
    return [VersionResponse.model_validate(v) for v in versions]


@router.post("/{contract_id}/amendments", response_model=ContractResponse)
async def propose_amendment(
    contract_id: uuid.UUID,
    payload: AmendmentRequest,
    claims: AccessTokenClaims = _WRITE,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractResponse:
    """After acceptance and before pickup: propose new terms. The other party must approve."""
    result = await use_cases.propose_amendment.execute(
        tenant_id=claims.tenant_id,
        actor_user_id=claims.subject,
        contract_id=contract_id,
        terms=ContractTermsCommand(**payload.terms.model_dump()),
        reason=payload.reason,
    )
    return ContractResponse.model_validate(result)


@router.post("/{contract_id}/amendments/approve", response_model=ContractResponse)
async def approve_amendment(
    contract_id: uuid.UUID,
    claims: AccessTokenClaims = _WRITE,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractResponse:
    """The other party agrees; the new terms apply."""
    result = await use_cases.approve_amendment.execute(
        tenant_id=claims.tenant_id, actor_user_id=claims.subject, contract_id=contract_id
    )
    return ContractResponse.model_validate(result)


@router.post("/{contract_id}/amendments/decline", response_model=ContractResponse)
async def decline_amendment(
    contract_id: uuid.UUID,
    claims: AccessTokenClaims = _WRITE,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractResponse:
    """The other party refuses; the terms stay as they were."""
    result = await use_cases.close_amendment.execute(
        tenant_id=claims.tenant_id, actor_user_id=claims.subject, contract_id=contract_id
    )
    return ContractResponse.model_validate(result)


@router.post("/{contract_id}/amendments/withdraw", response_model=ContractResponse)
async def withdraw_amendment(
    contract_id: uuid.UUID,
    claims: AccessTokenClaims = _WRITE,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractResponse:
    """The proposer takes the amendment back."""
    result = await use_cases.close_amendment.execute(
        tenant_id=claims.tenant_id, actor_user_id=claims.subject, contract_id=contract_id
    )
    return ContractResponse.model_validate(result)


@router.get("/{contract_id}/compliance", response_model=ComplianceResponse, dependencies=_SETTLE)
async def contract_compliance(
    contract_id: uuid.UUID,
    claims: AccessTokenClaims = _READ,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ComplianceResponse:
    """The delivery checked against the contract: delay, quantity, grade and the amount owed."""
    report = await use_cases.compliance.execute(tenant_id=claims.tenant_id, contract_id=contract_id)
    return ComplianceResponse.model_validate(report)


@router.post("/{contract_id}/settlement", response_model=ContractResponse, dependencies=_SETTLE)
async def confirm_payment(
    contract_id: uuid.UUID,
    claims: AccessTokenClaims = _WRITE,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractResponse:
    """The seller confirms payment received, the buyer payment sent. Both settle the contract."""
    result = await use_cases.confirm_payment.execute(
        tenant_id=claims.tenant_id, actor_user_id=claims.subject, contract_id=contract_id
    )
    return ContractResponse.model_validate(result)


@router.post("/{contract_id}/dispute", response_model=ContractResponse, dependencies=_SETTLE)
async def dispute_contract(
    contract_id: uuid.UUID,
    payload: DisputeRequest,
    claims: AccessTokenClaims = _WRITE,
    use_cases: ContractUseCases = Depends(get_contract_use_cases),
) -> ContractResponse:
    """Either party, after shipping: report that the delivery went wrong."""
    result = await use_cases.dispute.execute(
        tenant_id=claims.tenant_id,
        actor_user_id=claims.subject,
        contract_id=contract_id,
        reason=payload.reason,
    )
    return ContractResponse.model_validate(result)
