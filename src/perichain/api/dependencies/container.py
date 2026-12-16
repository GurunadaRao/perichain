from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import timedelta
from typing import cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.contracts.use_cases import (
    AcceptContractUseCase,
    ApproveAmendmentUseCase,
    CancelContractUseCase,
    CloseAmendmentUseCase,
    ConfirmPaymentUseCase,
    CounterContractUseCase,
    CreateContractUseCase,
    DisputeContractUseCase,
    GetComplianceUseCase,
    GetContractUseCase,
    ListContractEventsUseCase,
    ListContractsUseCase,
    ListContractVersionsUseCase,
    ListDisputesUseCase,
    OfferContractUseCase,
    ProposeAmendmentUseCase,
    RejectContractUseCase,
    ReleaseLapsedHoldsUseCase,
    ResolveDisputeUseCase,
)
from perichain.application.identity.authenticate import (
    AuthenticateUserUseCase,
    GetUserProfileUseCase,
    ListTenantsUseCase,
    LogoutAllUseCase,
    LogoutUseCase,
    RefreshAccessTokenUseCase,
)
from perichain.application.identity.onboarding import (
    ConfirmContactUseCase,
    GetOnboardingStatusUseCase,
    SubmitDesignationUseCase,
)
from perichain.application.identity.otp import SendOTPUseCase, VerifyOTPUseCase
from perichain.application.identity.password_reset import (
    RequestPasswordResetUseCase,
    ResetPasswordUseCase,
)
from perichain.application.identity.register_user import RegisterUserUseCase
from perichain.application.identity.registration_review import (
    ApproveRegistrationUseCase,
    ListRegistrationsUseCase,
    RejectRegistrationUseCase,
)
from perichain.application.identity.users import ListTenantUsersUseCase
from perichain.application.matching.use_case import MatchDemandUseCase
from perichain.application.notifications.service import NotificationService
from perichain.application.registry.use_cases import (
    GetProfileUseCase,
    ListListingsUseCase,
    ProjectMatchCandidatesUseCase,
    SetSuspensionUseCase,
    UpdateLocationUseCase,
    UpsertListingUseCase,
)
from perichain.application.shipments.use_cases import ShipmentService
from perichain.infrastructure.bootstrap import AppServices
from perichain.infrastructure.database.engine import get_db_session
from perichain.infrastructure.persistence.sqlalchemy_worker import SQLAlchemyWorkerStore


def get_services(request: Request) -> AppServices:
    services = getattr(request.app.state, "services", None)
    if services is None:
        raise RuntimeError("Application services are not configured.")
    return services


@dataclass(frozen=True, slots=True)
class IdentityUseCases:
    """One request-scoped composition of all identity use cases."""

    register: RegisterUserUseCase
    send_otp: SendOTPUseCase
    verify_otp: VerifyOTPUseCase
    authenticate: AuthenticateUserUseCase
    refresh: RefreshAccessTokenUseCase
    logout: LogoutUseCase
    logout_all: LogoutAllUseCase
    request_password_reset: RequestPasswordResetUseCase
    reset_password: ResetPasswordUseCase
    get_profile: GetUserProfileUseCase
    list_users: ListTenantUsersUseCase
    list_tenants: ListTenantsUseCase
    onboarding_status: GetOnboardingStatusUseCase
    confirm_contact: ConfirmContactUseCase
    submit_designation: SubmitDesignationUseCase
    list_registrations: ListRegistrationsUseCase
    approve_registration: ApproveRegistrationUseCase
    reject_registration: RejectRegistrationUseCase


@dataclass(frozen=True, slots=True)
class RegistryUseCases:
    """Own profile location and listings; every change refreshes the public search rows."""

    get_profile: GetProfileUseCase
    update_location: UpdateLocationUseCase
    upsert_listing: UpsertListingUseCase
    list_listings: ListListingsUseCase
    set_suspension: SetSuspensionUseCase


@dataclass(frozen=True, slots=True)
class ContractUseCases:
    """Contracts between two tenants; reservation always runs in the seller's own request."""

    create: CreateContractUseCase
    offer: OfferContractUseCase
    accept: AcceptContractUseCase
    reject: RejectContractUseCase
    cancel: CancelContractUseCase
    dispute: DisputeContractUseCase
    disputes: ListDisputesUseCase
    resolve: ResolveDisputeUseCase
    release_lapsed: ReleaseLapsedHoldsUseCase
    get: GetContractUseCase
    list: ListContractsUseCase
    events: ListContractEventsUseCase
    counter: CounterContractUseCase
    versions: ListContractVersionsUseCase
    propose_amendment: ProposeAmendmentUseCase
    approve_amendment: ApproveAmendmentUseCase
    close_amendment: CloseAmendmentUseCase
    compliance: GetComplianceUseCase
    confirm_payment: ConfirmPaymentUseCase


@dataclass(frozen=True, slots=True)
class MatchingUseCases:
    """One request-scoped composition of the matching workflow."""

    match_demand: MatchDemandUseCase


async def get_request_db_session(
    services: AppServices = Depends(get_services),
) -> AsyncGenerator[AsyncSession | None, None]:
    """Opens a transactional DB session only for DB-backed adapter sets."""
    if not services.uses_database:
        yield None
        return
    async for session in get_db_session():
        yield session


def get_identity_use_cases(
    request: Request,
    session: AsyncSession | None = Depends(get_request_db_session),
    services: AppServices = Depends(get_services),
) -> IdentityUseCases:
    db_session = cast(AsyncSession, session)
    users = services.user_repository_factory(db_session)
    tenants = services.tenant_repository_factory(db_session)
    applications = services.registration_repository_factory(db_session)
    profiles = services.profile_repository_factory(db_session)
    audit = services.audit_factory(db_session)
    policy = services.policy

    return IdentityUseCases(
        register=RegisterUserUseCase(
            users=users,
            tenants=tenants,
            applications=applications,
            hasher=services.password_hasher,
            audit=audit,
        ),
        send_otp=SendOTPUseCase(
            users=users,
            otp_service=services.otp_service,
            challenges=services.challenge_store,
            cache=services.cache,
            audit=audit,
            policy=policy,
        ),
        verify_otp=VerifyOTPUseCase(
            users=users,
            challenges=services.challenge_store,
            otp_service=services.otp_service,
            audit=audit,
        ),
        authenticate=AuthenticateUserUseCase(
            users=users,
            tenants=tenants,
            hasher=services.password_hasher,
            tokens=services.token_service,
            audit=audit,
            policy=policy,
            cache=services.cache,
            security_events=services.security_events,
        ),
        refresh=RefreshAccessTokenUseCase(
            users=users, tenants=tenants, tokens=services.token_service, audit=audit
        ),
        logout=LogoutUseCase(tokens=services.token_service, audit=audit),
        logout_all=LogoutAllUseCase(tokens=services.token_service, audit=audit),
        request_password_reset=RequestPasswordResetUseCase(
            users=users, otp_service=services.otp_service, cache=services.cache, policy=policy
        ),
        reset_password=ResetPasswordUseCase(
            users=users,
            otp_service=services.otp_service,
            cache=services.cache,
            hasher=services.password_hasher,
            tokens=services.token_service,
            audit=audit,
            policy=policy,
        ),
        get_profile=GetUserProfileUseCase(users=users),
        list_users=ListTenantUsersUseCase(users=users),
        list_tenants=ListTenantsUseCase(tenants=tenants),
        onboarding_status=GetOnboardingStatusUseCase(
            users=users, applications=applications, audit=audit
        ),
        confirm_contact=ConfirmContactUseCase(users=users, applications=applications, audit=audit),
        submit_designation=SubmitDesignationUseCase(
            users=users, applications=applications, profiles=profiles, audit=audit
        ),
        list_registrations=ListRegistrationsUseCase(
            users=users, applications=applications, profiles=profiles, audit=audit
        ),
        approve_registration=ApproveRegistrationUseCase(
            users=users,
            applications=applications,
            profiles=profiles,
            audit=audit,
            geocoder=services.geocoder,
            carriers=services.carrier_directory_factory(db_session),
        ),
        reject_registration=RejectRegistrationUseCase(
            users=users, applications=applications, profiles=profiles, audit=audit
        ),
    )


def get_registry_use_cases(
    session: AsyncSession | None = Depends(get_request_db_session),
    services: AppServices = Depends(get_services),
) -> RegistryUseCases:
    db_session = cast(AsyncSession, session)
    profiles = services.profile_repository_factory(db_session)
    listings = services.listing_repository_factory(db_session)
    project = ProjectMatchCandidatesUseCase(
        profiles=profiles,
        listings=listings,
        projection=services.candidate_projection_factory(db_session),
    )
    carriers = services.carrier_directory_factory(db_session)
    return RegistryUseCases(
        get_profile=GetProfileUseCase(profiles=profiles),
        update_location=UpdateLocationUseCase(
            profiles=profiles, geocoder=services.geocoder, project=project, carriers=carriers
        ),
        upsert_listing=UpsertListingUseCase(profiles=profiles, listings=listings, project=project),
        list_listings=ListListingsUseCase(listings=listings, project=project),
        set_suspension=SetSuspensionUseCase(
            profiles=profiles,
            project=project,
            audit=services.audit_factory(db_session),
            carriers=carriers,
        ),
    )


def get_contract_use_cases(
    session: AsyncSession | None = Depends(get_request_db_session),
    services: AppServices = Depends(get_services),
) -> ContractUseCases:
    db_session = cast(AsyncSession, session)
    contracts = services.contract_repository_factory(db_session)
    events = services.contract_event_factory(db_session)
    profiles = services.profile_repository_factory(db_session)
    inventory = services.inventory_factory(db_session)
    shipments = services.shipment_repository_factory(db_session)
    project = ProjectMatchCandidatesUseCase(
        profiles=profiles,
        listings=services.listing_repository_factory(db_session),
        projection=services.candidate_projection_factory(db_session),
    )
    return ContractUseCases(
        create=CreateContractUseCase(
            contracts=contracts,
            events=events,
            profiles=profiles,
            directory=services.directory_factory(db_session),
        ),
        offer=OfferContractUseCase(profiles=profiles, contracts=contracts, events=events, inventory=inventory, project=project),
        accept=AcceptContractUseCase(profiles=profiles, contracts=contracts, events=events, inventory=inventory, project=project),
        reject=RejectContractUseCase(contracts=contracts, events=events, inventory=inventory, project=project),
        cancel=CancelContractUseCase(
            shipments=shipments, contracts=contracts, events=events, inventory=inventory, project=project
        ),
        dispute=DisputeContractUseCase(
            shipments=shipments, contracts=contracts, events=events, inventory=inventory, project=project
        ),
        disputes=ListDisputesUseCase(
            contracts=contracts, events=events, shipments=shipments, store=services.object_store
        ),
        resolve=ResolveDisputeUseCase(
            contracts=contracts,
            events=events,
            shipments=shipments,
            compliance=services.compliance_repository_factory(db_session),
        ),
        release_lapsed=ReleaseLapsedHoldsUseCase(
            shipments=shipments, contracts=contracts, events=events, inventory=inventory, project=project
        ),
        get=GetContractUseCase(contracts=contracts),
        list=ListContractsUseCase(contracts=contracts),
        events=ListContractEventsUseCase(contracts=contracts, events=events),
        counter=CounterContractUseCase(
            profiles=profiles, contracts=contracts, events=events, inventory=inventory, project=project
        ),
        versions=ListContractVersionsUseCase(contracts=contracts),
        propose_amendment=ProposeAmendmentUseCase(
            profiles=profiles, contracts=contracts, events=events, inventory=inventory, project=project
        ),
        approve_amendment=ApproveAmendmentUseCase(
            profiles=profiles, contracts=contracts, events=events, inventory=inventory, project=project
        ),
        close_amendment=CloseAmendmentUseCase(
            contracts=contracts, events=events, inventory=inventory, project=project
        ),
        compliance=GetComplianceUseCase(
            contracts=contracts, compliance=services.compliance_repository_factory(db_session)
        ),
        confirm_payment=ConfirmPaymentUseCase(
            contracts=contracts,
            events=events,
            settlements=services.settlement_repository_factory(db_session),
        ),
    )


def get_shipment_service(
    session: AsyncSession | None = Depends(get_request_db_session),
    services: AppServices = Depends(get_services),
) -> ShipmentService:
    db_session = cast(AsyncSession, session)
    profiles = services.profile_repository_factory(db_session)
    return ShipmentService(
        shipments=services.shipment_repository_factory(db_session),
        contracts=services.contract_repository_factory(db_session),
        contract_events=services.contract_event_factory(db_session),
        inventory=services.inventory_factory(db_session),
        project=ProjectMatchCandidatesUseCase(
            profiles=profiles,
            listings=services.listing_repository_factory(db_session),
            projection=services.candidate_projection_factory(db_session),
        ),
        profiles=profiles,
        carriers=services.carrier_directory_factory(db_session),
        store=services.object_store,
        compliance=services.compliance_repository_factory(db_session),
        inspection_window=timedelta(hours=services.settings.INSPECTION_WINDOW_HOURS),
    )


def get_worker_store(
    session: AsyncSession | None = Depends(get_request_db_session),
) -> SQLAlchemyWorkerStore:
    return SQLAlchemyWorkerStore(cast(AsyncSession, session))


def get_notification_service(
    session: AsyncSession | None = Depends(get_request_db_session),
    services: AppServices = Depends(get_services),
) -> NotificationService:
    return NotificationService(
        notifications=services.notification_repository_factory(cast(AsyncSession, session)),
        inspection_window=timedelta(hours=services.settings.INSPECTION_WINDOW_HOURS),
    )


def get_matching_use_cases(
    session: AsyncSession | None = Depends(get_request_db_session),
    services: AppServices = Depends(get_services),
) -> MatchingUseCases:
    db_session = cast(AsyncSession, session)
    search = services.counterparty_search_factory(db_session)
    return MatchingUseCases(
        match_demand=MatchDemandUseCase(search=search, policy=services.matching_policy)
    )
