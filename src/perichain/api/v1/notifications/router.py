from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response, status

from perichain.api.dependencies.auth import require_permissions
from perichain.api.dependencies.container import get_notification_service
from perichain.api.v1.notifications.schemas import (
    NotificationResponse,
    PendingResponse,
    PreferencesBody,
    UnreadCountResponse,
)
from perichain.api.v1.shipments.settle import settle_lapsed_deliveries
from perichain.application.notifications.service import NotificationService
from perichain.application.ports.identity import AccessTokenClaims
from perichain.domain.identity.permissions import Permission

router = APIRouter(prefix="/notifications", tags=["Notifications"])

_CLAIMS = Depends(require_permissions(Permission.NOTIFICATIONS_MANAGE))
_SERVICE = Depends(get_notification_service)
# A lapsed inspection window is settled before anyone reads, as on contracts and shipments.
_SETTLE = [Depends(settle_lapsed_deliveries)]


@router.get("", response_model=list[NotificationResponse], dependencies=_SETTLE)
async def list_notifications(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    claims: AccessTokenClaims = _CLAIMS,
    service: NotificationService = _SERVICE,
) -> list[NotificationResponse]:
    """What the other parties did that concerns you, newest first."""
    items = await service.feed(claims.tenant_id, limit=limit, offset=offset)
    return [NotificationResponse.model_validate(item) for item in items]


@router.get("/unread-count", response_model=UnreadCountResponse)
async def unread_count(
    claims: AccessTokenClaims = _CLAIMS, service: NotificationService = _SERVICE
) -> UnreadCountResponse:
    return UnreadCountResponse(unread=await service.unread_count(claims.tenant_id))


@router.post("/read", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def mark_read(claims: AccessTokenClaims = _CLAIMS, service: NotificationService = _SERVICE) -> Response:
    """Everything up to now counts as read."""
    await service.mark_read(claims.tenant_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/pending", response_model=list[PendingResponse], dependencies=_SETTLE)
async def pending(
    claims: AccessTokenClaims = _CLAIMS, service: NotificationService = _SERVICE
) -> list[PendingResponse]:
    """What waits on you now. An item disappears once you act on it."""
    return [PendingResponse.model_validate(item) for item in await service.pending(claims.tenant_id)]


@router.get("/preferences", response_model=PreferencesBody)
async def get_preferences(
    claims: AccessTokenClaims = _CLAIMS, service: NotificationService = _SERVICE
) -> PreferencesBody:
    return PreferencesBody(email=await service.email_enabled(claims.tenant_id))


@router.put("/preferences", response_model=PreferencesBody)
async def put_preferences(
    payload: PreferencesBody, claims: AccessTokenClaims = _CLAIMS, service: NotificationService = _SERVICE
) -> PreferencesBody:
    """Turning email off leaves the in-app centre as it is."""
    await service.set_email_enabled(claims.tenant_id, payload.email)
    return payload
