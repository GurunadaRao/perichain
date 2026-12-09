from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query

from perichain.api.dependencies.auth import require_permissions
from perichain.api.dependencies.container import get_shipment_service
from perichain.api.v1.shipments.schemas import (
    AssignRequest,
    CarrierResponse,
    CheckpointRequest,
    CreateShipmentRequest,
    PhotoRequest,
    PhotoUploadResponse,
    ProblemRequest,
    ProofRequest,
    ShipmentHistoryResponse,
    ShipmentPageResponse,
    ShipmentResponse,
)
from perichain.api.v1.shipments.settle import settle_lapsed_deliveries
from perichain.application.ports.identity import AccessTokenClaims
from perichain.application.shipments.use_cases import ShipmentService, ShipmentView
from perichain.domain.identity.permissions import Permission
from perichain.domain.shipments.shipment import Actor, Role

router = APIRouter(tags=["Shipments"])

_READ = Depends(require_permissions(Permission.SHIPMENTS_READ))
_WRITE = Depends(require_permissions(Permission.SHIPMENTS_WRITE))
_SERVICE = Depends(get_shipment_service)
_SETTLE = [Depends(settle_lapsed_deliveries)]


def _actor(claims: AccessTokenClaims) -> Actor:
    return Actor(claims.tenant_id, claims.subject)


def _out(view: ShipmentView) -> ShipmentResponse:
    return ShipmentResponse.model_validate(view)


@router.get("/carriers", response_model=list[CarrierResponse])
async def list_carriers(
    limit: int = Query(default=20, ge=1, le=100),
    claims: AccessTokenClaims = _READ,
    service: ShipmentService = _SERVICE,
) -> list[CarrierResponse]:
    """Approved logistics providers, nearest to your business first."""
    return [
        CarrierResponse(profile_id=c.profile_id, legal_name=c.legal_name, distance_km=km)
        for c, km in await service.nearby_carriers(_actor(claims), limit=limit)
    ]


@router.post("/contracts/{contract_id}/shipment", response_model=ShipmentResponse, status_code=201)
async def create_shipment(
    contract_id: uuid.UUID,
    payload: CreateShipmentRequest,
    claims: AccessTokenClaims = _WRITE,
    service: ShipmentService = _SERVICE,
) -> ShipmentResponse:
    """The seller plans the delivery of an accepted contract."""
    return _out(await service.create(_actor(claims), contract_id, **payload.model_dump()))


@router.get("/shipments", response_model=ShipmentPageResponse, dependencies=_SETTLE)
async def list_shipments(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    claims: AccessTokenClaims = _READ,
    service: ShipmentService = _SERVICE,
) -> ShipmentPageResponse:
    page = await service.page(_actor(claims), limit=limit, offset=offset)
    return ShipmentPageResponse.model_validate(page)


@router.get("/shipments/{shipment_id}", response_model=ShipmentResponse, dependencies=_SETTLE)
async def get_shipment(
    shipment_id: uuid.UUID,
    claims: AccessTokenClaims = _READ,
    service: ShipmentService = _SERVICE,
) -> ShipmentResponse:
    return _out(await service.get(_actor(claims), shipment_id))


@router.get("/shipments/{shipment_id}/events", response_model=ShipmentHistoryResponse)
async def shipment_events(
    shipment_id: uuid.UUID,
    claims: AccessTokenClaims = _READ,
    service: ShipmentService = _SERVICE,
) -> ShipmentHistoryResponse:
    """The delivery timeline, in order, with a tamper check."""
    return ShipmentHistoryResponse.model_validate(await service.history(_actor(claims), shipment_id))


@router.post("/shipments/{shipment_id}/assign", response_model=ShipmentResponse)
async def assign_carrier(
    shipment_id: uuid.UUID,
    payload: AssignRequest,
    claims: AccessTokenClaims = _WRITE,
    service: ShipmentService = _SERVICE,
) -> ShipmentResponse:
    view = await service.assign(
        _actor(claims),
        shipment_id,
        carrier=Role(payload.carrier) if payload.carrier else None,
        carrier_profile_id=payload.carrier_profile_id,
    )
    return _out(view)


@router.post("/shipments/{shipment_id}/decline", response_model=ShipmentResponse)
async def decline_shipment(
    shipment_id: uuid.UUID,
    claims: AccessTokenClaims = _WRITE,
    service: ShipmentService = _SERVICE,
) -> ShipmentResponse:
    return _out(await service.decline(_actor(claims), shipment_id))


@router.post("/shipments/{shipment_id}/pickup", response_model=ShipmentResponse)
async def pickup_shipment(
    shipment_id: uuid.UUID,
    claims: AccessTokenClaims = _WRITE,
    service: ShipmentService = _SERVICE,
) -> ShipmentResponse:
    """The seller hands the goods over; the reserved stock leaves the listing."""
    return _out(await service.pickup(_actor(claims), shipment_id))


@router.post("/shipments/{shipment_id}/depart", response_model=ShipmentResponse)
async def depart_shipment(
    shipment_id: uuid.UUID,
    claims: AccessTokenClaims = _WRITE,
    service: ShipmentService = _SERVICE,
) -> ShipmentResponse:
    return _out(await service.depart(_actor(claims), shipment_id))


@router.post("/shipments/{shipment_id}/arrive", response_model=ShipmentResponse)
async def arrive_shipment(
    shipment_id: uuid.UUID,
    claims: AccessTokenClaims = _WRITE,
    service: ShipmentService = _SERVICE,
) -> ShipmentResponse:
    return _out(await service.arrive(_actor(claims), shipment_id))


@router.post("/shipments/{shipment_id}/deliver", response_model=ShipmentResponse)
async def deliver_shipment(
    shipment_id: uuid.UUID,
    claims: AccessTokenClaims = _WRITE,
    service: ShipmentService = _SERVICE,
) -> ShipmentResponse:
    """The carrier says the goods were handed over; the buyer's inspection window starts."""
    return _out(await service.deliver(_actor(claims), shipment_id))


@router.post("/shipments/{shipment_id}/checkpoints", response_model=ShipmentResponse)
async def add_checkpoint(
    shipment_id: uuid.UUID,
    payload: CheckpointRequest,
    claims: AccessTokenClaims = _WRITE,
    service: ShipmentService = _SERVICE,
) -> ShipmentResponse:
    return _out(await service.checkpoint(_actor(claims), shipment_id, **payload.model_dump()))


@router.post("/shipments/{shipment_id}/problem", response_model=ShipmentResponse)
async def report_problem(
    shipment_id: uuid.UUID,
    payload: ProblemRequest,
    claims: AccessTokenClaims = _WRITE,
    service: ShipmentService = _SERVICE,
) -> ShipmentResponse:
    return _out(await service.report_problem(_actor(claims), shipment_id, payload.reason))


@router.post("/shipments/{shipment_id}/problem/clear", response_model=ShipmentResponse)
async def clear_problem(
    shipment_id: uuid.UUID,
    claims: AccessTokenClaims = _WRITE,
    service: ShipmentService = _SERVICE,
) -> ShipmentResponse:
    return _out(await service.clear_problem(_actor(claims), shipment_id))


@router.post("/shipments/{shipment_id}/photos", response_model=PhotoUploadResponse)
async def photo_upload(
    shipment_id: uuid.UUID,
    payload: PhotoRequest,
    claims: AccessTokenClaims = _WRITE,
    service: ShipmentService = _SERVICE,
) -> PhotoUploadResponse:
    """A short-lived grant for the buyer to upload one delivery photo."""
    grant = await service.photo_upload(
        _actor(claims), shipment_id, content_type=payload.content_type
    )
    return PhotoUploadResponse.model_validate(grant)


@router.post("/shipments/{shipment_id}/proof", response_model=ShipmentResponse, dependencies=_SETTLE)
async def record_proof(
    shipment_id: uuid.UUID,
    payload: ProofRequest,
    claims: AccessTokenClaims = _WRITE,
    service: ShipmentService = _SERVICE,
) -> ShipmentResponse:
    """The buyer accepts (contract fulfilled) or rejects (dispute opened)."""
    view = await service.record_proof(
        _actor(claims),
        shipment_id,
        quantity_received_kg=payload.quantity_received_kg,
        received_grade=payload.received_grade,
        condition=payload.condition,
        accepted=payload.accepted,
        notes=payload.notes,
        photo_keys=tuple(payload.photo_keys),
    )
    return _out(view)
