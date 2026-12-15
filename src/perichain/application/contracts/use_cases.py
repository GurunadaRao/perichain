from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from perichain.application.contracts.dto import (
    ContractActionCommand,
    ContractEventList,
    ContractEventView,
    ContractPage,
    ContractResult,
    ContractTermsCommand,
    ContractTermsResult,
    ContractVersionView,
    CreateContractCommand,
    DisputeResult,
    to_domain_terms,
)
from perichain.application.ports.completion import IComplianceRepository, ISettlementRepository
from perichain.application.ports.inventory import IInventoryLockPort
from perichain.application.ports.repositories import (
    IBusinessProfileRepository,
    IContractEventLog,
    IContractRepository,
    IPublicDirectory,
)
from perichain.application.ports.shipments import IShipmentRepository
from perichain.application.ports.storage import IObjectStore
from perichain.application.registry.use_cases import ProjectMatchCandidatesUseCase
from perichain.application.shipments.sync import ContractChange, sync_shipment
from perichain.application.shipments.use_cases import proof_view
from perichain.domain.common.exceptions import EntityNotFoundException, InvariantViolationException
from perichain.domain.contracts.aggregate import Contract, Party
from perichain.domain.contracts.compliance import ComplianceReport, evaluate
from perichain.domain.contracts.events import ContractEvent, EventHead, verify_chain
from perichain.domain.contracts.state_machine import ContractState
from perichain.domain.registry.profile import ProfileStatus
from perichain.domain.shipments.shipment import Actor


def _validate_pagination(limit: int, offset: int) -> None:
    if not 1 <= limit <= 100:
        raise InvariantViolationException(
            "Limit must be between 1 and 100.",
            details=[{"field": "limit", "issue": "Invalid pagination limit."}],
        )
    if offset < 0:
        raise InvariantViolationException(
            "Offset cannot be negative.",
            details=[{"field": "offset", "issue": "Invalid pagination offset."}],
        )


async def _load_for_party(
    contracts: IContractRepository, tenant_id: uuid.UUID, contract_id: uuid.UUID, *, lock: bool
) -> tuple[Contract, Party]:
    """Row-level security already hides other tenants' contracts; the party check repeats it
    so a stranger's id and a missing id both read as 404."""
    contract = await (
        contracts.get_for_update_participant(contract_id) if lock else contracts.get_for_participant(contract_id)
    )
    party = contract.party_of(tenant_id) if contract else None
    if contract is None or party is None:
        raise EntityNotFoundException("Contract", contract_id)
    return contract, party


class CreateContractUseCase:
    """Drafts a contract. The creator must be an approved business; the other side is picked
    from the public search results by ``profile_id``."""

    def __init__(
        self,
        *,
        contracts: IContractRepository,
        events: IContractEventLog,
        profiles: IBusinessProfileRepository,
        directory: IPublicDirectory,
    ) -> None:
        self._contracts = contracts
        self._events = events
        self._profiles = profiles
        self._directory = directory

    async def execute(
        self, *, tenant_id: uuid.UUID, actor_user_id: uuid.UUID, command: CreateContractCommand
    ) -> ContractResult:
        mine = await self._profiles.get_for_tenant(tenant_id)
        if mine is None or mine.status is not ProfileStatus.VERIFIED:
            raise InvariantViolationException("Your business must be approved before you can create contracts.")
        other = await self._directory.find_by_profile(command.counterparty_profile_id)
        if other is None:
            raise EntityNotFoundException("Business", command.counterparty_profile_id)
        if other.tenant_id == tenant_id:
            raise InvariantViolationException("A contract needs two different businesses.")

        i_am_buyer = command.my_role is Party.BUYER
        contract = Contract(
            buyer_tenant_id=tenant_id if i_am_buyer else other.tenant_id,
            seller_tenant_id=other.tenant_id if i_am_buyer else tenant_id,
            creator_tenant_id=tenant_id,
            initiated_by=command.my_role,
            created_by_user_id=actor_user_id,
            buyer_name=mine.legal_name if i_am_buyer else other.legal_name,
            seller_name=other.legal_name if i_am_buyer else mine.legal_name,
            active_terms=to_domain_terms(command.terms),
        )
        await self._contracts.save(contract)
        await self._events.append(
            contract.created(actor_user_id=actor_user_id, head=await self._events.head(contract.id))
        )
        return ContractResult.from_entity(contract, tenant_id)


def _party_label(contract: Contract, tenant_id: uuid.UUID) -> str:
    party = contract.party_of(tenant_id)
    return party.value if party else "PLATFORM"


class _ActionUseCase:
    """Shared flow for offer, accept, reject and cancel.

    The contract row is locked first, so concurrent or repeated requests are serialised:
    the second one finds the contract already moved and returns it unchanged, with no second
    reservation and no second event. Stock is only ever reserved in the seller's session,
    because it is the seller's request that reaches the seller's listing under tenant RLS.
    """

    def __init__(
        self,
        *,
        contracts: IContractRepository,
        events: IContractEventLog,
        inventory: IInventoryLockPort,
        project: ProjectMatchCandidatesUseCase,
    ) -> None:
        self._contracts = contracts
        self._events = events
        self._inventory = inventory
        self._project = project

    async def _run(
        self,
        *,
        tenant_id: uuid.UUID,
        contract_id: uuid.UUID,
        already: Callable[[Contract, Party], bool],
        act: Callable[[Contract, Party], Awaitable[ContractEvent]],
        after: Callable[[Contract, Party], Awaitable[None]] | None = None,
    ) -> ContractResult:
        contract, party = await _load_for_party(self._contracts, tenant_id, contract_id, lock=True)
        if already(contract, party):
            return ContractResult.from_entity(contract, tenant_id)
        event = await act(contract, party)
        if after is not None:
            await after(contract, party)
        await self._events.append(event)
        await self._contracts.save(contract)
        return ContractResult.from_entity(contract, tenant_id)

    async def _reserve(self, contract: Contract, listing_id: uuid.UUID | None) -> None:
        """Seller's session: hold the stock, then refresh the seller's public search rows."""
        if listing_id is None:
            raise InvariantViolationException(
                "Name the listing to reserve.",
                details=[{"field": "listing_id", "issue": "Required for a seller."}],
            )
        await self._inventory.lock_listing(
            listing_id=listing_id,
            contract_id=contract.id,
            buyer_tenant_id=contract.buyer_tenant_id,
            seller_tenant_id=contract.seller_tenant_id,
            quantity_kg=float(contract.active_terms.quantity_kg),
            product_category=contract.active_terms.product_category,
        )
        await self._project.execute(contract.seller_tenant_id)

    async def _release(self, contract: Contract, party: Party) -> None:
        if contract.locked_listing_id is None:
            return
        await self._inventory.release(contract_id=contract.id)
        if party is Party.SELLER:  # only the seller's session can refresh its search rows
            await self._project.execute(contract.seller_tenant_id)


class _CommitUseCase(_ActionUseCase):
    """Actions that take on a new obligation: a suspended business may not."""

    def __init__(
        self,
        *,
        profiles: IBusinessProfileRepository,
        contracts: IContractRepository,
        events: IContractEventLog,
        inventory: IInventoryLockPort,
        project: ProjectMatchCandidatesUseCase,
    ) -> None:
        super().__init__(contracts=contracts, events=events, inventory=inventory, project=project)
        self._profiles = profiles

    async def _require_verified(self, tenant_id: uuid.UUID) -> None:
        mine = await self._profiles.get_for_tenant(tenant_id)
        if mine is None or mine.status is not ProfileStatus.VERIFIED:
            raise InvariantViolationException("Your business is not currently approved.")


class OfferContractUseCase(_CommitUseCase):
    """The initiating party sends its draft. A seller reserves stock at this point."""

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        contract_id: uuid.UUID,
        command: ContractActionCommand,
    ) -> ContractResult:
        async def act(contract: Contract, party: Party) -> ContractEvent:
            await self._require_verified(tenant_id)
            head = await self._events.head(contract.id)
            return contract.offer(
                actor_tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                head=head,
                listing_id=command.listing_id if party is Party.SELLER else None,
            )

        async def after(contract: Contract, party: Party) -> None:
            if party is Party.SELLER:
                await self._reserve(contract, command.listing_id)

        return await self._run(
            tenant_id=tenant_id,
            contract_id=contract_id,
            already=lambda c, p: c.state is ContractState.OFFERED and p is c.initiated_by,
            act=act,
            after=after,
        )


class AcceptContractUseCase(_CommitUseCase):
    """The other party signs. A seller accepting a buyer's offer reserves stock here."""

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        contract_id: uuid.UUID,
        command: ContractActionCommand,
    ) -> ContractResult:
        async def act(contract: Contract, party: Party) -> ContractEvent:
            await self._require_verified(tenant_id)
            head = await self._events.head(contract.id)
            return contract.accept(
                actor_tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                head=head,
                listing_id=command.listing_id if party is Party.SELLER else None,
            )

        async def after(contract: Contract, party: Party) -> None:
            if party is Party.SELLER:
                await self._reserve(contract, command.listing_id)

        return await self._run(
            tenant_id=tenant_id,
            contract_id=contract_id,
            already=lambda c, p: c.state is ContractState.ACCEPTED and p is not c.proposer,
            act=act,
            after=after,
        )


class RejectContractUseCase(_ActionUseCase):
    """The non-initiating party declines an offer; any reservation is released."""

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        contract_id: uuid.UUID,
        command: ContractActionCommand,
    ) -> ContractResult:
        async def act(contract: Contract, _party: Party) -> ContractEvent:
            return contract.reject(
                actor_tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                head=await self._events.head(contract.id),
                reason=command.reason,
            )

        return await self._run(
            tenant_id=tenant_id,
            contract_id=contract_id,
            already=lambda c, p: c.state is ContractState.CANCELLED and p is not c.proposer,
            act=act,
            after=self._release,
        )


class _ShipmentAwareUseCase(_ActionUseCase):
    """Actions that must keep the contract's shipment in step."""

    def __init__(
        self,
        *,
        shipments: IShipmentRepository,
        contracts: IContractRepository,
        events: IContractEventLog,
        inventory: IInventoryLockPort,
        project: ProjectMatchCandidatesUseCase,
    ) -> None:
        super().__init__(contracts=contracts, events=events, inventory=inventory, project=project)
        self._shipments = shipments

    async def _cancelled(self, contract: Contract, party: Party, actor: Actor) -> None:
        await self._release(contract, party)
        await sync_shipment(self._shipments, contract.id, actor, ContractChange.CANCELLED)


class CancelContractUseCase(_ShipmentAwareUseCase):
    """Either party, while the contract is a draft, offered or accepted."""

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        contract_id: uuid.UUID,
        command: ContractActionCommand,
    ) -> ContractResult:
        async def act(contract: Contract, _party: Party) -> ContractEvent:
            return contract.cancel(
                actor_tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                head=await self._events.head(contract.id),
                reason=command.reason,
            )

        return await self._run(
            tenant_id=tenant_id,
            contract_id=contract_id,
            already=lambda c, _p: c.state is ContractState.CANCELLED,
            act=act,
            after=lambda c, p: self._cancelled(c, p, Actor(tenant_id, actor_user_id)),
        )


class DisputeContractUseCase(_ShipmentAwareUseCase):
    """Either party reports that a shipment went wrong; the platform decides."""

    async def execute(
        self, *, tenant_id: uuid.UUID, actor_user_id: uuid.UUID, contract_id: uuid.UUID, reason: str
    ) -> ContractResult:
        async def act(contract: Contract, _party: Party) -> ContractEvent:
            return contract.dispute(
                actor_tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                head=await self._events.head(contract.id),
                reason=reason,
            )

        return await self._run(
            tenant_id=tenant_id,
            contract_id=contract_id,
            already=lambda c, _p: c.state is ContractState.DISPUTED,
            act=act,
            after=lambda c, _p: sync_shipment(
                self._shipments, c.id, Actor(tenant_id, actor_user_id), ContractChange.DISPUTED
            ),
        )


class ListDisputesUseCase:
    """Platform admin: open disputes with the reason each was raised and any delivery proof."""

    def __init__(
        self,
        *,
        contracts: IContractRepository,
        events: IContractEventLog,
        shipments: IShipmentRepository,
        store: IObjectStore,
    ) -> None:
        self._contracts = contracts
        self._events = events
        self._shipments = shipments
        self._store = store

    async def execute(self, *, limit: int, offset: int) -> list[DisputeResult]:
        _validate_pagination(limit, offset)
        results = []
        # ponytail: one event query per dispute (at most 100); join if disputes ever pile up.
        for contract in await self._contracts.list_disputed(limit=limit, offset=offset):
            raised = [e for e in await self._events.list_for_contract(contract.id) if e.action == "DISPUTED"]
            shipment = await self._shipments.get_by_contract(contract.id)
            results.append(
                DisputeResult(
                    id=contract.id,
                    buyer_name=contract.buyer_name,
                    seller_name=contract.seller_name,
                    commodity_name=contract.active_terms.commodity_name,
                    quantity_kg=float(contract.active_terms.quantity_kg),
                    raised_by=_party_label(contract, raised[-1].actor_tenant_id),
                    reason=str(raised[-1].payload.get("reason", "")),
                    proof=await proof_view(self._shipments, self._store, shipment.id) if shipment else None,
                )
            )
        return results


class ResolveDisputeUseCase:
    def __init__(
        self,
        *,
        contracts: IContractRepository,
        events: IContractEventLog,
        shipments: IShipmentRepository,
        compliance: IComplianceRepository,
    ) -> None:
        self._contracts = contracts
        self._events = events
        self._shipments = shipments
        self._compliance = compliance

    async def execute(
        self,
        *,
        admin_tenant_id: uuid.UUID,
        admin_user_id: uuid.UUID,
        contract_id: uuid.UUID,
        outcome: ContractState,
        note: str,
    ) -> ContractState:
        contract = await self._contracts.get_for_update_participant(contract_id)
        if contract is None:  # unknown, or never disputed and so invisible to the platform
            raise EntityNotFoundException("Contract", contract_id)
        # Checked while the row still reads as disputed: that is what lets the platform write it.
        shipment = await self._shipments.get_by_contract(contract.id)
        proof = await self._shipments.proof(shipment.id) if shipment else None
        await self._compliance.add(
            evaluate(
                contract.id,
                contract.active_terms,
                delivered_at=shipment.delivered_at if shipment else None,
                received_kg=proof.quantity_received_kg if proof else None,
                received_grade=proof.received_grade if proof else None,
                proved=proof is not None,
            ),
            buyer_tenant_id=contract.buyer_tenant_id,
            seller_tenant_id=contract.seller_tenant_id,
        )
        event = contract.resolve(
            outcome,
            actor_tenant_id=admin_tenant_id,
            actor_user_id=admin_user_id,
            head=await self._events.head(contract.id),
            note=note,
        )
        await self._events.append(event)
        await self._contracts.save(contract)
        change = ContractChange.UPHELD if outcome is ContractState.FULFILLED else ContractChange.BREACHED
        await sync_shipment(self._shipments, contract.id, Actor(admin_tenant_id, admin_user_id), change)
        return contract.state


class CounterContractUseCase(_CommitUseCase):
    """The party who did not send the latest version answers with new terms.

    A seller's counter holds stock for the new terms (it names the listing); a buyer's
    counter frees any hold, since the seller has not agreed to the new terms yet.
    """

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        contract_id: uuid.UUID,
        terms: ContractTermsCommand,
        command: ContractActionCommand,
    ) -> ContractResult:
        held = False

        async def act(contract: Contract, party: Party) -> ContractEvent:
            nonlocal held
            await self._require_verified(tenant_id)
            held = contract.locked_listing_id is not None
            return contract.counter(
                to_domain_terms(terms),
                actor_tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                head=await self._events.head(contract.id),
                note=command.reason,
                listing_id=command.listing_id if party is Party.SELLER else None,
            )

        async def after(contract: Contract, party: Party) -> None:
            if party is Party.SELLER:
                await self._reserve(contract, command.listing_id)
            elif held:
                await self._inventory.release(contract_id=contract.id)

        return await self._run(
            tenant_id=tenant_id,
            contract_id=contract_id,
            already=lambda _c, _p: False,  # a repeat is refused: the sender cannot answer itself
            act=act,
            after=after,
        )


class ProposeAmendmentUseCase(_CommitUseCase):
    """After acceptance and before pickup, either party proposes new terms."""

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        contract_id: uuid.UUID,
        terms: ContractTermsCommand,
        reason: str,
    ) -> ContractResult:
        async def act(contract: Contract, _party: Party) -> ContractEvent:
            await self._require_verified(tenant_id)
            return contract.propose_amendment(
                to_domain_terms(terms),
                actor_tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                head=await self._events.head(contract.id),
                reason=reason,
            )

        return await self._run(
            tenant_id=tenant_id,
            contract_id=contract_id,
            already=lambda _c, _p: False,
            act=act,
        )


class ApproveAmendmentUseCase(_CommitUseCase):
    """The other party agrees. When the seller approves a change of quantity, the hold is
    resized in the same request, so an amendment the seller cannot cover is refused."""

    async def execute(
        self, *, tenant_id: uuid.UUID, actor_user_id: uuid.UUID, contract_id: uuid.UUID
    ) -> ContractResult:
        async def act(contract: Contract, _party: Party) -> ContractEvent:
            await self._require_verified(tenant_id)
            return contract.approve_amendment(
                actor_tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                head=await self._events.head(contract.id),
            )

        async def after(contract: Contract, party: Party) -> None:
            if party is Party.SELLER:  # a buyer cannot touch the seller's stock; pickup resizes it
                await self._inventory.resize(
                    contract_id=contract.id, quantity_kg=float(contract.active_terms.quantity_kg)
                )
                await self._project.execute(contract.seller_tenant_id)

        return await self._run(
            tenant_id=tenant_id,
            contract_id=contract_id,
            already=lambda _c, _p: False,
            act=act,
            after=after,
        )


class CloseAmendmentUseCase(_ActionUseCase):
    """The other party declines, or the proposer withdraws. Open to a suspended business."""

    async def execute(
        self, *, tenant_id: uuid.UUID, actor_user_id: uuid.UUID, contract_id: uuid.UUID
    ) -> ContractResult:
        async def act(contract: Contract, _party: Party) -> ContractEvent:
            return contract.close_amendment(
                actor_tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                head=await self._events.head(contract.id),
            )

        return await self._run(
            tenant_id=tenant_id,
            contract_id=contract_id,
            already=lambda _c, _p: False,
            act=act,
        )


class ConfirmPaymentUseCase:
    """Payment happens outside the platform. The seller records it received, the buyer
    sent; once both have, the contract is SETTLED."""

    def __init__(
        self,
        *,
        contracts: IContractRepository,
        events: IContractEventLog,
        settlements: ISettlementRepository,
    ) -> None:
        self._contracts = contracts
        self._events = events
        self._settlements = settlements

    async def execute(
        self, *, tenant_id: uuid.UUID, actor_user_id: uuid.UUID, contract_id: uuid.UUID
    ) -> ContractResult:
        contract, party = await _load_for_party(self._contracts, tenant_id, contract_id, lock=True)
        done = await self._settlements.parties(contract.id)
        if party in done or contract.state is ContractState.SETTLED:
            return ContractResult.from_entity(contract, tenant_id)
        first = contract.confirm_payment(
            actor_tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            head=await self._events.head(contract.id),
        )
        await self._settlements.add(
            contract.id,
            party,
            buyer_tenant_id=contract.buyer_tenant_id,
            seller_tenant_id=contract.seller_tenant_id,
            user_id=actor_user_id,
        )
        await self._events.append(first)
        if done:  # the other side confirmed earlier: both have now
            settled = contract.settle(
                actor_tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                head=EventHead(seq=first.seq, hash=first.hash),
            )
            await self._events.append(settled)
            await self._contracts.save(contract)
        return ContractResult.from_entity(contract, tenant_id)


class GetComplianceUseCase:
    """How the delivery measured up against the contract. Written when the contract closes."""

    def __init__(self, *, contracts: IContractRepository, compliance: IComplianceRepository) -> None:
        self._contracts = contracts
        self._compliance = compliance

    async def execute(self, *, tenant_id: uuid.UUID, contract_id: uuid.UUID) -> ComplianceReport:
        await _load_for_party(self._contracts, tenant_id, contract_id, lock=False)
        report = await self._compliance.get(contract_id)
        if report is None:
            raise EntityNotFoundException("Compliance report", contract_id)
        return report


class ListContractVersionsUseCase:
    def __init__(self, *, contracts: IContractRepository) -> None:
        self._contracts = contracts

    async def execute(self, *, tenant_id: uuid.UUID, contract_id: uuid.UUID) -> list[ContractVersionView]:
        await _load_for_party(self._contracts, tenant_id, contract_id, lock=False)
        return [
            ContractVersionView(
                version_number=v.version_number,
                kind=v.kind,
                proposed_by=v.proposed_by,
                change_reason=v.change_reason,
                terms=ContractTermsResult.from_terms(v.terms),
                created_at=v.created_at,
            )
            for v in await self._contracts.list_versions(contract_id)
        ]


class ReleaseLapsedHoldsUseCase(_ShipmentAwareUseCase):
    """Seller's session: cancel contracts still holding stock after their delivery window.

    Runs when the seller opens its listings, and from the worker. Goods already shipped
    are not touched.
    """

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        contract_id: uuid.UUID | None = None,
        source: str | None = None,
    ) -> None:
        def settled(contract: Contract, _party: Party) -> bool:
            holding = contract.state in (ContractState.OFFERED, ContractState.NEGOTIATING, ContractState.ACCEPTED)
            return not (holding and contract.is_expired())

        async def act(contract: Contract, _party: Party) -> ContractEvent:
            return contract.cancel(
                actor_tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                head=await self._events.head(contract.id),
                reason="Delivery window passed",
                source=source,
            )

        for held in await self._contracts.list_held_by_seller():
            if contract_id is not None and held.id != contract_id:
                continue
            if not settled(held, Party.SELLER):  # _run re-checks under the row lock
                await self._run(
                    tenant_id=tenant_id,
                    contract_id=held.id,
                    already=settled,
                    act=act,
                    after=lambda c, p: self._cancelled(c, p, Actor(tenant_id, actor_user_id)),
                )


class GetContractUseCase:
    def __init__(self, *, contracts: IContractRepository) -> None:
        self._contracts = contracts

    async def execute(self, *, tenant_id: uuid.UUID, contract_id: uuid.UUID) -> ContractResult:
        contract, _ = await _load_for_party(self._contracts, tenant_id, contract_id, lock=False)
        return ContractResult.from_entity(contract, tenant_id)


class ListContractsUseCase:
    def __init__(self, *, contracts: IContractRepository) -> None:
        self._contracts = contracts

    async def execute(
        self, *, tenant_id: uuid.UUID, limit: int, offset: int, state: ContractState | None = None
    ) -> ContractPage:
        _validate_pagination(limit, offset)
        items = await self._contracts.list_for_participant(limit=limit, offset=offset, state=state)
        total = await self._contracts.count_for_participant(state=state)
        return ContractPage(
            items=tuple(ContractResult.from_entity(c, tenant_id) for c in items if c.party_of(tenant_id)),
            total=total,
            limit=limit,
            offset=offset,
        )


class ListContractEventsUseCase:
    """The contract's history for either party, through an allow-list view."""

    def __init__(self, *, contracts: IContractRepository, events: IContractEventLog) -> None:
        self._contracts = contracts
        self._events = events

    async def execute(self, *, tenant_id: uuid.UUID, contract_id: uuid.UUID) -> ContractEventList:
        contract, _ = await _load_for_party(self._contracts, tenant_id, contract_id, lock=False)
        events = await self._events.list_for_contract(contract_id)
        views = []
        for event in events:
            version, state = event.payload.get("version"), event.payload.get("state")
            views.append(
                ContractEventView(
                    seq=event.seq,
                    action=event.action,
                    party=_party_label(contract, event.actor_tenant_id),
                    occurred_at=event.occurred_at,
                    version=version if isinstance(version, int) else None,
                    state=state if isinstance(state, str) else None,
                )
            )
        return ContractEventList(items=tuple(views), chain_valid=verify_chain(events))


__all__ = [
    "AcceptContractUseCase",
    "ApproveAmendmentUseCase",
    "CancelContractUseCase",
    "CloseAmendmentUseCase",
    "ConfirmPaymentUseCase",
    "CounterContractUseCase",
    "CreateContractUseCase",
    "GetComplianceUseCase",
    "ListContractVersionsUseCase",
    "ProposeAmendmentUseCase",
    "DisputeContractUseCase",
    "ListDisputesUseCase",
    "ResolveDisputeUseCase",
    "GetContractUseCase",
    "ListContractEventsUseCase",
    "ListContractsUseCase",
    "OfferContractUseCase",
    "RejectContractUseCase",
    "ReleaseLapsedHoldsUseCase",
]
