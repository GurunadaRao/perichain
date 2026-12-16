from __future__ import annotations

import uuid
from decimal import Decimal

from perichain.application.identity.audit import record_audit_event
from perichain.application.ports.geocoding import IGeocoder
from perichain.application.ports.identity import IAuditSink
from perichain.application.ports.repositories import (
    IBusinessProfileRepository,
    ICandidateProjection,
    IListingRepository,
)
from perichain.application.ports.shipments import ICarrierDirectory
from perichain.domain.catalog.matching import category_vector
from perichain.domain.catalog.models import CounterpartyCandidate
from perichain.domain.common.events import AuditAction
from perichain.domain.common.exceptions import EntityNotFoundException, InvariantViolationException
from perichain.domain.common.value_objects import GeoCoordinates
from perichain.domain.registry.listing import Listing
from perichain.domain.registry.profile import BusinessProfile, ProfileStatus


class ProjectMatchCandidatesUseCase:
    """Rebuilds one tenant's public search rows from its profile and listings.

    Called in the same transaction as every listing or location change. A profile that is
    not VERIFIED and successfully geocoded projects nothing, which is how suspension and a
    failed geocode keep a tenant out of search.
    """

    def __init__(
        self,
        *,
        profiles: IBusinessProfileRepository,
        listings: IListingRepository,
        projection: ICandidateProjection,
    ) -> None:
        self._profiles = profiles
        self._listings = listings
        self._projection = projection

    async def execute(self, tenant_id: uuid.UUID) -> None:
        profile = await self._profiles.get_for_tenant(tenant_id)
        rows: list[CounterpartyCandidate] = []
        if profile is not None and profile.searchable:
            assert profile.latitude is not None and profile.longitude is not None
            where = GeoCoordinates(latitude=profile.latitude, longitude=profile.longitude)
            for listing in await self._listings.list_for_tenant(tenant_id):
                rows.append(
                    CounterpartyCandidate(
                        profile_id=profile.id,
                        tenant_id=tenant_id,
                        legal_name=profile.legal_name,
                        country=profile.country,
                        coordinates=where,
                        capability_vector=category_vector(listing.product_category),
                        verification_status="VERIFIED",
                        product_category=listing.product_category,
                        available_kg=float(listing.free_kg),
                    )
                )
        await self._projection.replace_for_tenant(tenant_id, rows)


async def _verified_profile(profiles: IBusinessProfileRepository, tenant_id: uuid.UUID) -> BusinessProfile:
    profile = await profiles.get_for_tenant(tenant_id)
    if profile is None:
        raise EntityNotFoundException("Business profile", tenant_id)
    if profile.status is not ProfileStatus.VERIFIED:
        raise InvariantViolationException("Your business must be approved first.")
    return profile


class GetProfileUseCase:
    def __init__(self, *, profiles: IBusinessProfileRepository) -> None:
        self._profiles = profiles

    async def execute(self, tenant_id: uuid.UUID) -> BusinessProfile:
        profile = await self._profiles.get_for_tenant(tenant_id)
        if profile is None:
            raise EntityNotFoundException("Business profile", tenant_id)
        return profile


class UpdateLocationUseCase:
    """Moves an approved business. Name and GSTIN/land id are not editable here."""

    def __init__(
        self,
        *,
        profiles: IBusinessProfileRepository,
        geocoder: IGeocoder,
        project: ProjectMatchCandidatesUseCase,
        carriers: ICarrierDirectory,
    ) -> None:
        self._profiles = profiles
        self._geocoder = geocoder
        self._project = project
        self._carriers = carriers

    async def execute(
        self, *, tenant_id: uuid.UUID, address_line: str, pin_code: str, state: str
    ) -> BusinessProfile:
        current = await _verified_profile(self._profiles, tenant_id)
        moved = BusinessProfile(  # re-runs every validation
            id=current.id,
            created_at=current.created_at,
            tenant_id=tenant_id,
            role=current.role,
            legal_name=current.legal_name,
            gstin=current.gstin,
            land_identifier=current.land_identifier,
            address_line=address_line,
            pin_code=pin_code,
            state=state,
            country=current.country,
            status=current.status,
        )
        found = self._geocoder.lookup(country=moved.country, pin_code=moved.pin_code)
        moved.set_location(found.latitude if found else None, found.longitude if found else None)
        await self._profiles.save(moved)
        await self._project.execute(tenant_id)
        await self._carriers.sync(moved)
        return moved


class UpsertListingUseCase:
    """Sets how much of a product is available. Reserved stock is kept."""

    def __init__(
        self,
        *,
        profiles: IBusinessProfileRepository,
        listings: IListingRepository,
        project: ProjectMatchCandidatesUseCase,
    ) -> None:
        self._profiles = profiles
        self._listings = listings
        self._project = project

    async def execute(
        self, *, tenant_id: uuid.UUID, product_category: str, available_kg: Decimal
    ) -> Listing:
        profile = await _verified_profile(self._profiles, tenant_id)
        category = product_category.strip().upper()
        existing = await self._listings.get_by_category(tenant_id, category)
        listing = Listing(
            tenant_id=tenant_id,
            profile_id=profile.id,
            product_category=category,
            available_kg=available_kg,
            reserved_kg=existing.reserved_kg if existing else Decimal("0"),
        )
        if existing is not None:
            listing.id, listing.created_at = existing.id, existing.created_at
        await self._listings.save(listing)
        await self._project.execute(tenant_id)
        return listing


class ListListingsUseCase:
    """A seller's own stock. Reading it also refreshes its public search rows: a buyer who
    releases a reservation cannot touch the seller's data, so the seller's next look catches
    the numbers up (reserved stock is derived from active reservations on every read)."""

    def __init__(self, *, listings: IListingRepository, project: ProjectMatchCandidatesUseCase) -> None:
        self._listings = listings
        self._project = project

    async def execute(self, tenant_id: uuid.UUID) -> list[Listing]:
        items = await self._listings.list_for_tenant(tenant_id)
        await self._project.execute(tenant_id)
        return items


class SetSuspensionUseCase:
    """Platform admin suspends or reinstates a business (platform-scope session).

    Suspension removes it from search at once. The platform cannot read a business's
    stock, so after reinstatement its search rows return when it next opens its listings.
    Contracts already accepted are left to their parties.
    """

    def __init__(
        self,
        *,
        profiles: IBusinessProfileRepository,
        project: ProjectMatchCandidatesUseCase,
        audit: IAuditSink,
        carriers: ICarrierDirectory,
    ) -> None:
        self._carriers = carriers
        self._profiles = profiles
        self._project = project
        self._audit = audit

    async def execute(
        self, *, tenant_id: uuid.UUID, admin_id: uuid.UUID, suspend: bool, reason: str
    ) -> BusinessProfile:
        profile = await self._profiles.get_for_tenant(tenant_id)
        if profile is None:
            raise EntityNotFoundException("Business profile", tenant_id)
        if suspend:
            profile.suspend()
        else:
            profile.reinstate()
        await self._profiles.save(profile)
        if suspend:
            await self._project.execute(tenant_id)
        await self._carriers.sync(profile)
        await record_audit_event(
            self._audit,
            tenant_id=tenant_id,
            actor_user_id=admin_id,
            action=AuditAction.BUSINESS_SUSPENDED if suspend else AuditAction.BUSINESS_REINSTATED,
            entity_type="BusinessProfile",
            entity_id=profile.id,
            payload={"reason": reason},
        )
        return profile
