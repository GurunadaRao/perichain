from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.identity.authenticate import (
    AuthenticateUserUseCase,
    GetUserProfileUseCase,
    ListTenantsUseCase,
    LogoutUseCase,
    RefreshAccessTokenUseCase,
)
from perichain.application.identity.otp import SendOTPUseCase, VerifyOTPUseCase
from perichain.application.identity.register_user import RegisterUserUseCase
from perichain.application.identity.users import ListTenantUsersUseCase
from perichain.application.matching.use_case import MatchDemandUseCase
from perichain.infrastructure.bootstrap import AppServices
from perichain.infrastructure.database.engine import get_db_session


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
    get_profile: GetUserProfileUseCase
    list_users: ListTenantUsersUseCase
    list_tenants: ListTenantsUseCase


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
    audit = services.audit_factory(db_session)
    policy = services.policy

    return IdentityUseCases(
        register=RegisterUserUseCase(users=users, tenants=tenants, hasher=services.password_hasher, audit=audit),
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
            hasher=services.password_hasher,
            tokens=services.token_service,
            audit=audit,
            policy=policy,
        ),
        refresh=RefreshAccessTokenUseCase(users=users, tokens=services.token_service, audit=audit),
        logout=LogoutUseCase(tokens=services.token_service, audit=audit),
        get_profile=GetUserProfileUseCase(users=users),
        list_users=ListTenantUsersUseCase(users=users),
        list_tenants=ListTenantsUseCase(tenants=tenants),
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
