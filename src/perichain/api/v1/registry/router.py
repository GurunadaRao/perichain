from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.api.dependencies.auth import require_permissions
from perichain.api.dependencies.container import (
    ContractUseCases,
    RegistryUseCases,
    get_contract_use_cases,
    get_registry_use_cases,
    get_request_db_session,
)
from perichain.api.v1.registry.schemas import (
    ListingRequest,
    ListingResponse,
    LocationRequest,
    ProfileResponse,
)
from perichain.application.ports.identity import AccessTokenClaims
from perichain.domain.identity.permissions import Permission

router = APIRouter(prefix="/registry", tags=["Registry"])

_MANAGE = Depends(require_permissions(Permission.REGISTRY_MANAGE))
_STOCK = Depends(require_permissions(Permission.LISTINGS_MANAGE))


@router.get("/profile", response_model=ProfileResponse)
async def get_profile(
    claims: AccessTokenClaims = _MANAGE,
    use_cases: RegistryUseCases = Depends(get_registry_use_cases),
) -> ProfileResponse:
    """Your own business profile (private to your tenant)."""
    return ProfileResponse.model_validate(await use_cases.get_profile.execute(claims.tenant_id))


@router.put("/profile", response_model=ProfileResponse)
async def update_location(
    payload: LocationRequest,
    claims: AccessTokenClaims = _MANAGE,
    use_cases: RegistryUseCases = Depends(get_registry_use_cases),
) -> ProfileResponse:
    """Move an approved business. Re-geocodes and refreshes your public search rows."""
    profile = await use_cases.update_location.execute(
        tenant_id=claims.tenant_id, **payload.model_dump()
    )
    return ProfileResponse.model_validate(profile)


@router.post("/listings", response_model=ListingResponse)
async def upsert_listing(
    payload: ListingRequest,
    claims: AccessTokenClaims = _STOCK,
    use_cases: RegistryUseCases = Depends(get_registry_use_cases),
) -> ListingResponse:
    """Set the quantity you have available for one product (created or replaced)."""
    listing = await use_cases.upsert_listing.execute(
        tenant_id=claims.tenant_id,
        product_category=payload.product_category,
        available_kg=payload.available_kg,
    )
    return ListingResponse.model_validate(listing)


@router.get("/listings", response_model=list[ListingResponse])
async def list_listings(
    claims: AccessTokenClaims = _STOCK,
    use_cases: RegistryUseCases = Depends(get_registry_use_cases),
    contracts: ContractUseCases = Depends(get_contract_use_cases),
    session: AsyncSession | None = Depends(get_request_db_session),
) -> list[ListingResponse]:
    """Your stock. Also releases holds on contracts whose delivery window has passed."""
    if session is not None:  # contracts exist only on PostgreSQL
        await contracts.release_lapsed.execute(tenant_id=claims.tenant_id, actor_user_id=claims.subject)
    return [
        ListingResponse.model_validate(item)
        for item in await use_cases.list_listings.execute(claims.tenant_id)
    ]
