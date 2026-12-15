from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from perichain.application.ports.completion import IComplianceRepository
from perichain.application.ports.inventory import IInventoryLockPort
from perichain.application.ports.repositories import (
    IBusinessProfileRepository,
    IContractEventLog,
    IContractRepository,
)
from perichain.application.ports.shipments import Carrier, ICarrierDirectory, IShipmentRepository
from perichain.application.ports.storage import IObjectStore, PresignedUpload
from perichain.application.registry.use_cases import ProjectMatchCandidatesUseCase
from perichain.domain.common.exceptions import EntityNotFoundException, InvariantViolationException
from perichain.domain.common.value_objects import GeoCoordinates
from perichain.domain.contracts.aggregate import Contract
from perichain.domain.contracts.compliance import evaluate
from perichain.domain.contracts.events import EventHead, verify_chain
from perichain.domain.contracts.state_machine import ContractState
from perichain.domain.shipments.shipment import (
    AFTER_PICKUP,
    Actor,
    DeliveryProof,
    Role,
    Shipment,
    ShipmentEvent,
    ShipmentState,
)

PHOTO_TYPES = {"image/jpeg": "jpg", "image/png": "png"}
MAX_PHOTO_BYTES = 5 * 1024 * 1024
MAX_PHOTOS = 5
_UPLOAD_CATEGORY = "pod-upload"
_SEALED_CATEGORY = "pod"


@dataclass(frozen=True, slots=True)
class ProofView:
    quantity_received_kg: float
    received_grade: str | None
    condition: str
    accepted: bool
    notes: str | None
    photo_urls: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ShipmentView:
    id: uuid.UUID
    contract_id: uuid.UUID | None  # hidden from an outside carrier
    my_role: Role
    state: ShipmentState
    carrier_name: str | None
    details: dict[str, str | float]
    vehicle_number: str
    driver_name: str
    driver_phone: str
    planned_pickup_at: datetime
    delivered_at: datetime | None
    proof: ProofView | None = None


@dataclass(frozen=True, slots=True)
class ShipmentPage:
    items: tuple[ShipmentView, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class ShipmentEventView:
    seq: int
    action: str
    by: str
    state: str
    occurred_at: datetime | None
    latitude: float | None
    longitude: float | None
    note: str | None
    reason: str | None


@dataclass(frozen=True, slots=True)
class ShipmentHistory:
    items: tuple[ShipmentEventView, ...]
    chain_valid: bool


async def proof_view(
    shipments: IShipmentRepository, store: IObjectStore, shipment_id: uuid.UUID
) -> ProofView | None:
    proof = await shipments.proof(shipment_id)
    if proof is None:
        return None
    urls = [await store.generate_presigned_url(key) for key in proof.photo_keys]
    return ProofView(
        quantity_received_kg=proof.quantity_received_kg,
        received_grade=proof.received_grade,
        condition=proof.condition,
        accepted=proof.accepted,
        notes=proof.notes,
        photo_urls=tuple(urls),
    )


def _view(shipment: Shipment, tenant_id: uuid.UUID, proof: ProofView | None = None) -> ShipmentView:
    role = shipment.role_of(tenant_id)
    assert role is not None
    return ShipmentView(
        id=shipment.id,
        contract_id=None if role is Role.CARRIER else shipment.contract_id,
        my_role=role,
        state=shipment.state,
        carrier_name=shipment.carrier_name,
        details=shipment.details,
        vehicle_number=shipment.vehicle_number,
        driver_name=shipment.driver_name,
        driver_phone=shipment.driver_phone,
        planned_pickup_at=shipment.planned_pickup_at,
        delivered_at=shipment.delivered_at,
        proof=proof,
    )


class ShipmentService:
    """Every shipment action. Row locks are always taken contract first, then shipment.

    An outside carrier cannot see the contract, so its actions lock only the shipment and
    never change the contract.
    """

    def __init__(
        self,
        *,
        shipments: IShipmentRepository,
        contracts: IContractRepository,
        contract_events: IContractEventLog,
        inventory: IInventoryLockPort,
        project: ProjectMatchCandidatesUseCase,
        profiles: IBusinessProfileRepository,
        carriers: ICarrierDirectory,
        store: IObjectStore,
        compliance: IComplianceRepository,
        inspection_window: timedelta,
    ) -> None:
        self._compliance = compliance
        self._shipments = shipments
        self._contracts = contracts
        self._contract_events = contract_events
        self._inventory = inventory
        self._project = project
        self._profiles = profiles
        self._carriers = carriers
        self._store = store
        self._window = inspection_window

    # -- loading -------------------------------------------------------------
    async def _load(
        self, actor: Actor, shipment_id: uuid.UUID, *, lock: bool = False
    ) -> tuple[Shipment, Role]:
        shipment = await self._shipments.get(shipment_id, lock=lock)
        role = shipment.role_of(actor.tenant_id) if shipment else None
        if shipment is None or role is None:
            raise EntityNotFoundException("Shipment", shipment_id)
        return shipment, role

    async def _load_with_contract(
        self, actor: Actor, shipment_id: uuid.UUID, *, allowed: Role
    ) -> tuple[Contract, Shipment]:
        """For the seller or buyer: locks the contract, then the shipment."""
        found, role = await self._load(actor, shipment_id)
        if role is not allowed:
            raise InvariantViolationException(
                f"Only the {allowed.value.lower()} can do this.", code=f"NOT_SHIPMENT_{allowed.value}"
            )
        contract = await self._contracts.get_for_update_participant(found.contract_id)
        if contract is None:
            raise EntityNotFoundException("Shipment", shipment_id)
        shipment, _ = await self._load(actor, shipment_id, lock=True)
        return contract, shipment

    async def _write_report(
        self,
        contract: Contract,
        shipment: Shipment,
        *,
        received_kg: float | None,
        received_grade: str | None,
        proved: bool,
    ) -> None:
        """Checks the delivery against the contract once, when the contract closes."""
        report = evaluate(
            contract.id,
            contract.active_terms,
            delivered_at=shipment.delivered_at,
            received_kg=received_kg,
            received_grade=received_grade,
            proved=proved,
        )
        await self._compliance.add(
            report, buyer_tenant_id=contract.buyer_tenant_id, seller_tenant_id=contract.seller_tenant_id
        )

    async def _store_step(self, shipment: Shipment, event: ShipmentEvent) -> None:
        await self._shipments.append(event)
        await self._shipments.save(shipment)

    async def _apply(
        self,
        actor: Actor,
        shipment_id: uuid.UUID,
        step: Callable[[Shipment, EventHead], ShipmentEvent],
        *,
        reaches: ShipmentState | None = None,
    ) -> ShipmentView:
        """A carrier repeating a step it already took gets the shipment back unchanged."""
        shipment, _ = await self._load(actor, shipment_id, lock=True)
        repeat = shipment.state is reaches and shipment.carrier_tenant_id == actor.tenant_id
        if not repeat:
            await self._store_step(shipment, step(shipment, await self._shipments.head(shipment.id)))
        return _view(shipment, actor.tenant_id)

    # -- reading -------------------------------------------------------------
    async def get(self, actor: Actor, shipment_id: uuid.UUID) -> ShipmentView:
        shipment, _ = await self._load(actor, shipment_id)
        proof = await proof_view(self._shipments, self._store, shipment.id)
        return _view(shipment, actor.tenant_id, proof)

    async def page(self, actor: Actor, *, limit: int, offset: int) -> ShipmentPage:
        items = await self._shipments.list_mine(limit=limit, offset=offset)
        return ShipmentPage(
            items=tuple(_view(s, actor.tenant_id) for s in items),
            total=await self._shipments.count_mine(),
            limit=limit,
            offset=offset,
        )

    async def history(self, actor: Actor, shipment_id: uuid.UUID) -> ShipmentHistory:
        await self._load(actor, shipment_id)
        events = await self._shipments.events(shipment_id)
        views = []
        for event in events:
            data = event.payload
            latitude, longitude = data.get("latitude"), data.get("longitude")
            note, reason = data.get("note"), data.get("reason")
            views.append(
                ShipmentEventView(
                    seq=event.seq,
                    action=event.action,
                    by=str(data.get("by")),
                    state=str(data.get("state")),
                    occurred_at=event.occurred_at,
                    latitude=None if latitude is None else float(latitude),
                    longitude=None if longitude is None else float(longitude),
                    note=None if note is None else str(note),
                    reason=None if reason is None else str(reason),
                )
            )
        return ShipmentHistory(items=tuple(views), chain_valid=verify_chain(events))  # type: ignore[arg-type]

    async def nearby_carriers(self, actor: Actor, *, limit: int) -> list[tuple[Carrier, float | None]]:
        mine = await self._profiles.get_for_tenant(actor.tenant_id)
        origin = (
            GeoCoordinates(latitude=mine.latitude, longitude=mine.longitude)
            if mine and mine.latitude is not None and mine.longitude is not None
            else None
        )

        def distance(carrier: Carrier) -> float | None:
            if origin is None:
                return None
            there = GeoCoordinates(latitude=carrier.latitude, longitude=carrier.longitude)
            return origin.distance_to_km(there)

        found = [(c, distance(c)) for c in await self._carriers.list_all()]
        found.sort(key=lambda pair: (pair[1] or 0.0, pair[0].legal_name))
        return found[:limit]

    # -- seller --------------------------------------------------------------
    async def create(
        self,
        actor: Actor,
        contract_id: uuid.UUID,
        *,
        vehicle_number: str,
        driver_name: str,
        driver_phone: str,
        planned_pickup_at: datetime,
    ) -> ShipmentView:
        contract = await self._contracts.get_for_update_participant(contract_id)
        if contract is None or contract.party_of(actor.tenant_id) is None:
            raise EntityNotFoundException("Contract", contract_id)
        if actor.tenant_id != contract.seller_tenant_id:
            raise InvariantViolationException("Only the seller can plan the shipment.")
        existing = await self._shipments.get_by_contract(contract_id)
        if existing is not None:
            return _view(existing, actor.tenant_id)
        if contract.state is not ContractState.ACCEPTED:
            raise InvariantViolationException(
                f"Contract must be ACCEPTED (current state: {contract.state.value}).",
                code="CONTRACT_NOT_ACCEPTED",
            )
        terms = contract.active_terms
        shipment = Shipment(
            contract_id=contract.id,
            buyer_tenant_id=contract.buyer_tenant_id,
            seller_tenant_id=contract.seller_tenant_id,
            details={
                "buyer_name": contract.buyer_name,
                "seller_name": contract.seller_name,
                "commodity_name": terms.commodity_name,
                "quantity_kg": float(terms.quantity_kg),
                "temperature_min_c": terms.temperature_range.min_celsius,
                "temperature_max_c": terms.temperature_range.max_celsius,
                "pickup_latitude": terms.pickup_location.latitude,
                "pickup_longitude": terms.pickup_location.longitude,
                "delivery_latitude": terms.delivery_location.latitude,
                "delivery_longitude": terms.delivery_location.longitude,
                "delivery_window_start": terms.delivery_window_start.isoformat(),
                "delivery_window_end": terms.delivery_window_end.isoformat(),
            },
            vehicle_number=vehicle_number,
            driver_name=driver_name,
            driver_phone=driver_phone,
            planned_pickup_at=planned_pickup_at,
        )
        await self._shipments.save(shipment)
        await self._shipments.append(shipment.event("CREATED", actor, EventHead()))
        return _view(shipment, actor.tenant_id)

    async def assign(
        self,
        actor: Actor,
        shipment_id: uuid.UUID,
        *,
        carrier: Role | None,
        carrier_profile_id: uuid.UUID | None,
    ) -> ShipmentView:
        shipment, _ = await self._load(actor, shipment_id, lock=True)
        if carrier is Role.SELLER:
            tenant, name = shipment.seller_tenant_id, str(shipment.details["seller_name"])
        elif carrier is Role.BUYER:
            tenant, name = shipment.buyer_tenant_id, str(shipment.details["buyer_name"])
        elif carrier_profile_id is not None:
            found = await self._carriers.find(carrier_profile_id)
            if found is None:
                raise EntityNotFoundException("Carrier", carrier_profile_id)
            tenant, name = found.tenant_id, found.legal_name
        else:
            raise InvariantViolationException("Name a carrier.")
        repeat = (
            shipment.state is ShipmentState.ASSIGNED
            and shipment.carrier_tenant_id == tenant
            and actor.tenant_id == shipment.seller_tenant_id
        )
        if not repeat:
            head = await self._shipments.head(shipment.id)
            event = shipment.assign(actor, head, carrier_tenant_id=tenant, carrier_name=name)
            await self._store_step(shipment, event)
        return _view(shipment, actor.tenant_id)

    async def pickup(self, actor: Actor, shipment_id: uuid.UUID) -> ShipmentView:
        """The seller hands the goods over: stock leaves the listing, the contract is in transit."""
        contract, shipment = await self._load_with_contract(actor, shipment_id, allowed=Role.SELLER)
        if shipment.state in (*AFTER_PICKUP, ShipmentState.CLOSED):
            return _view(shipment, actor.tenant_id)
        event = shipment.pickup(actor, await self._shipments.head(shipment.id))
        shipped = contract.ship(
            actor_tenant_id=actor.tenant_id,
            actor_user_id=actor.user_id,
            head=await self._contract_events.head(contract.id),
        )
        # An amendment the buyer approved may have changed the quantity: hold what is now owed.
        await self._inventory.resize(contract_id=contract.id, quantity_kg=float(contract.active_terms.quantity_kg))
        await self._inventory.consume(contract_id=contract.id)
        await self._project.execute(contract.seller_tenant_id)
        await self._contract_events.append(shipped)
        await self._contracts.save(contract)
        await self._store_step(shipment, event)
        return _view(shipment, actor.tenant_id)

    # -- carrier -------------------------------------------------------------
    async def decline(self, actor: Actor, shipment_id: uuid.UUID) -> ShipmentView:
        return await self._apply(
            actor, shipment_id, lambda s, h: s.decline(actor, h), reaches=ShipmentState.PLANNED
        )

    async def depart(self, actor: Actor, shipment_id: uuid.UUID) -> ShipmentView:
        return await self._apply(
            actor, shipment_id, lambda s, h: s.depart(actor, h), reaches=ShipmentState.IN_TRANSIT
        )

    async def arrive(self, actor: Actor, shipment_id: uuid.UUID) -> ShipmentView:
        return await self._apply(
            actor, shipment_id, lambda s, h: s.arrive(actor, h), reaches=ShipmentState.ARRIVED
        )

    async def deliver(self, actor: Actor, shipment_id: uuid.UUID) -> ShipmentView:
        return await self._apply(
            actor, shipment_id, lambda s, h: s.deliver(actor, h), reaches=ShipmentState.DELIVERED
        )

    async def checkpoint(
        self,
        actor: Actor,
        shipment_id: uuid.UUID,
        *,
        latitude: float,
        longitude: float,
        note: str | None,
    ) -> ShipmentView:
        return await self._apply(
            actor,
            shipment_id,
            lambda s, h: s.checkpoint(actor, h, latitude=latitude, longitude=longitude, note=note),
        )

    # -- anyone on the shipment ----------------------------------------------
    async def report_problem(self, actor: Actor, shipment_id: uuid.UUID, reason: str) -> ShipmentView:
        return await self._apply(actor, shipment_id, lambda s, h: s.report_problem(actor, h, reason))

    async def clear_problem(self, actor: Actor, shipment_id: uuid.UUID) -> ShipmentView:
        return await self._apply(actor, shipment_id, lambda s, h: s.clear_problem(actor, h))

    # -- buyer ---------------------------------------------------------------
    async def photo_upload(
        self, actor: Actor, shipment_id: uuid.UUID, *, content_type: str
    ) -> PresignedUpload:
        shipment, role = await self._load(actor, shipment_id)
        if role is not Role.BUYER or shipment.state not in AFTER_PICKUP:
            raise InvariantViolationException("Only the buyer can add photos, to an open delivery.")
        extension = PHOTO_TYPES.get(content_type)
        if extension is None:
            raise InvariantViolationException("Photos must be JPEG or PNG.")
        return await self._store.generate_presigned_upload(
            tenant_id=actor.tenant_id,
            category=_UPLOAD_CATEGORY,
            entity_id=shipment.id,
            filename=f"{uuid.uuid4().hex}.{extension}",
            content_type=content_type,
            max_bytes=MAX_PHOTO_BYTES,
        )

    async def _seal_photos(
        self, actor: Actor, shipment_id: uuid.UUID, keys: tuple[str, ...]
    ) -> tuple[str, ...]:
        """Accepts only this buyer's uploads for this shipment, and copies each one to where
        its still-valid upload grant cannot overwrite it."""
        prefix = f"{actor.tenant_id}/{_UPLOAD_CATEGORY}/{shipment_id}/"
        sealed = []
        for key in dict.fromkeys(keys):
            name = key.removeprefix(prefix)
            kept = f"{actor.tenant_id}/{_SEALED_CATEGORY}/{shipment_id}/{name}"
            if not key.startswith(prefix) or "/" in name or not await self._store.seal(key, kept):
                raise InvariantViolationException(
                    "Unknown photo.", details=[{"field": "photo_keys", "issue": "Not uploaded."}]
                )
            sealed.append(kept)
        return tuple(sealed)

    async def record_proof(
        self,
        actor: Actor,
        shipment_id: uuid.UUID,
        *,
        quantity_received_kg: float,
        received_grade: str | None,
        condition: str,
        accepted: bool,
        notes: str | None,
        photo_keys: tuple[str, ...],
    ) -> ShipmentView:
        """Accepting fulfils the contract; rejecting opens a dispute. Written once."""
        contract, shipment = await self._load_with_contract(actor, shipment_id, allowed=Role.BUYER)
        if await self._shipments.proof(shipment.id) is None:
            if shipment.state not in AFTER_PICKUP or contract.state is not ContractState.IN_TRANSIT:
                raise InvariantViolationException(
                    "This delivery is not open for proof.", code="SHIPMENT_NOT_OPEN"
                )
            if len(photo_keys) > MAX_PHOTOS:
                raise InvariantViolationException(f"At most {MAX_PHOTOS} photos.")
            await self._shipments.add_proof(
                DeliveryProof(
                    shipment_id=shipment.id,
                    quantity_received_kg=quantity_received_kg,
                    received_grade=received_grade,
                    condition=condition,
                    accepted=accepted,
                    notes=notes,
                    photo_keys=await self._seal_photos(actor, shipment.id, photo_keys),
                    recorded_by_user_id=actor.user_id,
                )
            )
            head = await self._contract_events.head(contract.id)
            shipment_head = await self._shipments.head(shipment.id)
            if accepted:
                contract_event = contract.receive(
                    actor_tenant_id=actor.tenant_id, actor_user_id=actor.user_id, head=head
                )
                event = shipment.close(actor, shipment_head, "ACCEPTED")
                await self._write_report(
                    contract,
                    shipment,
                    received_kg=quantity_received_kg,
                    received_grade=received_grade,
                    proved=True,
                )
            else:
                contract_event = contract.dispute(
                    actor_tenant_id=actor.tenant_id,
                    actor_user_id=actor.user_id,
                    head=head,
                    reason=f"Delivery rejected: {condition}",
                )
                event = shipment.hold_for_dispute(actor, shipment_head)
            await self._contract_events.append(contract_event)
            await self._contracts.save(contract)
            await self._store_step(shipment, event)
        proof = await proof_view(self._shipments, self._store, shipment.id)
        return _view(shipment, actor.tenant_id, proof)

    # -- inspection window ---------------------------------------------------
    async def close_lapsed(
        self, actor: Actor, *, contract_id: uuid.UUID | None = None, source: str | None = None
    ) -> None:
        """Accepts deliveries the buyer left unanswered. Runs when the buyer or seller looks,
        and from the worker, one contract at a time and as the buyer."""
        cutoff = datetime.now(UTC) - self._window
        for due in await self._shipments.list_delivered_before(cutoff):
            if contract_id is not None and due.contract_id != contract_id:
                continue
            contract = await self._contracts.get_for_update_participant(due.contract_id)
            shipment = await self._shipments.get(due.id, lock=True)
            if (
                contract is None
                or shipment is None
                or contract.state is not ContractState.IN_TRANSIT
                or not shipment.window_lapsed(self._window)
            ):
                continue
            await self._contract_events.append(
                contract.accept_by_lapse(
                    actor_tenant_id=actor.tenant_id,
                    actor_user_id=actor.user_id,
                    head=await self._contract_events.head(contract.id),
                    source=source,
                )
            )
            await self._contracts.save(contract)
            await self._write_report(contract, shipment, received_kg=None, received_grade=None, proved=False)
            event = shipment.close(actor, await self._shipments.head(shipment.id), "AUTO_ACCEPTED")
            await self._store_step(shipment, event)
