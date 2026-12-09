from __future__ import annotations

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.api.dependencies.auth import require_permissions
from perichain.api.dependencies.container import get_request_db_session, get_shipment_service
from perichain.application.ports.identity import AccessTokenClaims
from perichain.application.shipments.use_cases import ShipmentService
from perichain.domain.identity.permissions import Permission
from perichain.domain.shipments.shipment import Actor


async def settle_lapsed_deliveries(
    claims: AccessTokenClaims = Depends(require_permissions(Permission.SHIPMENTS_READ)),
    service: ShipmentService = Depends(get_shipment_service),
    session: AsyncSession | None = Depends(get_request_db_session),
) -> None:
    """Accepts any of the caller's deliveries whose inspection window has closed."""
    if session is not None:  # shipments exist only on PostgreSQL
        await service.close_lapsed(Actor(claims.tenant_id, claims.subject))
