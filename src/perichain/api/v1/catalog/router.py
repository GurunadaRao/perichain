from __future__ import annotations

from fastapi import APIRouter, Depends, status

from perichain.api.dependencies.auth import require_permissions
from perichain.api.dependencies.container import (
    MatchingUseCases,
    get_matching_use_cases,
)
from perichain.api.v1.catalog.schemas import (
    CandidateMatchResponse,
    MatchDemandRequest,
    MatchDemandResponse,
)
from perichain.application.matching.dto import MatchDemandCommand
from perichain.application.ports.identity import AccessTokenClaims
from perichain.domain.identity.permissions import Permission

router = APIRouter(prefix="/catalog", tags=["Catalog & Matching"])


@router.post(
    "/match-demand",
    response_model=MatchDemandResponse,
    status_code=status.HTTP_200_OK,
)
async def match_demand(
    payload: MatchDemandRequest,
    claims: AccessTokenClaims = Depends(require_permissions(Permission.MATCH_EXECUTE)),
    use_cases: MatchingUseCases = Depends(get_matching_use_cases),
) -> MatchDemandResponse:
    """Rank verified counterparties with transparent research-equation scores."""
    result = await use_cases.match_demand.execute(
        tenant_id=claims.tenant_id,
        command=MatchDemandCommand(
            product_category=payload.product_category,
            quantity_kg=payload.quantity_kg,
            country=payload.country,
            latitude=payload.latitude,
            longitude=payload.longitude,
            interest_vector=tuple(payload.interest_vector),
            max_distance_km=payload.max_distance_km,
            limit=payload.limit,
        ),
    )
    return MatchDemandResponse(
        tenant_id=result.tenant_id,
        product_category=result.product_category,
        evaluated_count=result.evaluated_count,
        items=[CandidateMatchResponse.model_validate(item) for item in result.items],
    )
