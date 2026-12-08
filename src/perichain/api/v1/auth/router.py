from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Query, Request, status
from fastapi.responses import Response

from perichain.api.dependencies.auth import (
    get_current_claims,
    get_current_user,
    require_permissions,
)
from perichain.api.dependencies.container import (
    AppServices,
    IdentityUseCases,
    get_identity_use_cases,
    get_services,
)
from perichain.api.middlewares.security import resolve_client_ip
from perichain.api.v1.auth.schemas import (
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LoginRequest,
    LogoutRequest,
    OTPRequest,
    OTPResponse,
    OTPVerifyRequest,
    RefreshRequest,
    RegisteredUserResponse,
    RegisterRequest,
    ResetPasswordRequest,
    TenantListResponse,
    TenantSummaryResponse,
    TokenResponse,
    UserListResponse,
    UserProfileResponse,
)
from perichain.application.identity.dto import (
    AuthenticationResult,
    RegisterUserCommand,
    UserProfile,
)
from perichain.application.ports.identity import AccessTokenClaims, IOTPVerificationService
from perichain.domain.common.exceptions import OTPDeliveryFailedException
from perichain.domain.identity.otp import OTPChannel
from perichain.domain.identity.permissions import Permission

router = APIRouter(prefix="/auth", tags=["Identity & Access"])


def _token_response(result: AuthenticationResult) -> TokenResponse:
    return TokenResponse(
        access_token=result.tokens.access_token,
        refresh_token=result.tokens.refresh_token,
        token_type=result.tokens.token_type,
        expires_in=result.tokens.access_token_expires_in_seconds,
        user=UserProfileResponse.model_validate(result.user),
    )


@router.post("/register", response_model=RegisteredUserResponse, status_code=status.HTTP_201_CREATED)
async def register(
    payload: RegisterRequest,
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> RegisteredUserResponse:
    result = await use_cases.register.execute(
        RegisterUserCommand(
            tenant_name=payload.tenant_name,
            full_name=payload.full_name,
            email=payload.email,
            password=payload.password.get_secret_value(),
            phone_number=payload.phone_number,
            country=payload.country,
            role=payload.role,
        )
    )
    return RegisteredUserResponse.model_validate(result)


@router.post("/login", response_model=TokenResponse)
async def login(
    request: Request,
    payload: LoginRequest,
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
    services: AppServices = Depends(get_services),
) -> TokenResponse:
    result = await use_cases.authenticate.execute(
        email=payload.email,
        password=payload.password.get_secret_value(),
        # Same proxy-aware resolution the rate limiter uses (spoof-resistant).
        client_ip=resolve_client_ip(request, services.settings.trusted_proxy_networks),
    )
    return _token_response(result)


async def _send_reset_code(
    otp: IOTPVerificationService, challenge_id: uuid.UUID, destination: str
) -> None:
    try:
        await otp.deliver(challenge_id=challenge_id, destination=destination, channel=OTPChannel.EMAIL)
    except OTPDeliveryFailedException:
        pass  # already logged by the adapter; the caller can ask again


@router.post("/password/forgot", response_model=ForgotPasswordResponse, status_code=status.HTTP_202_ACCEPTED)
async def forgot_password(
    payload: ForgotPasswordRequest,
    background: BackgroundTasks,
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
    services: AppServices = Depends(get_services),
) -> ForgotPasswordResponse:
    pending = await use_cases.request_password_reset.execute(email=payload.email)
    if pending is None:
        return ForgotPasswordResponse()
    background.add_task(_send_reset_code, services.otp_service, pending.challenge_id, pending.destination)
    return ForgotPasswordResponse(dev_code=pending.dev_code if services.settings.allows_dev_otp else None)


@router.post("/password/reset", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def reset_password(
    request: Request,
    payload: ResetPasswordRequest,
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
    services: AppServices = Depends(get_services),
) -> Response:
    await use_cases.reset_password.execute(
        email=payload.email,
        code=payload.code,
        new_password=payload.new_password.get_secret_value(),
        client_ip=resolve_client_ip(request, services.settings.trusted_proxy_networks),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    payload: RefreshRequest,
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> TokenResponse:
    result = await use_cases.refresh.execute(refresh_token=payload.refresh_token)
    return _token_response(result)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def logout(
    payload: LogoutRequest | None = Body(default=None),
    claims: AccessTokenClaims = Depends(get_current_claims),
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> Response:
    # Optional typed body: empty body still works, malformed JSON now yields 422.
    await use_cases.logout.execute(
        refresh_token=payload.refresh_token if payload else None,
        claims=claims,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def logout_all(
    claims: AccessTokenClaims = Depends(get_current_claims),
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> Response:
    """Ends every session of the caller on every device, effective immediately."""
    await use_cases.logout_all.execute(claims=claims)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/otp/send", response_model=OTPResponse)
async def send_otp(
    payload: OTPRequest,
    claims: AccessTokenClaims = Depends(get_current_claims),
    _auth: AccessTokenClaims = Depends(require_permissions(Permission.OTP_MANAGE)),
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
    services: AppServices = Depends(get_services),
) -> OTPResponse:
    result = await use_cases.send_otp.execute(
        tenant_id=claims.tenant_id, user_id=claims.subject, channel=payload.channel
    )
    return OTPResponse(
        challenge_id=result.challenge_id,
        channel=result.channel,
        expires_in_seconds=result.expires_in_seconds,
        dev_code=(
            result.dev_code
            if services.settings.allows_dev_otp
            else None
        ),
    )


@router.post("/otp/verify", response_model=UserProfileResponse)
async def verify_otp(
    payload: OTPVerifyRequest,
    claims: AccessTokenClaims = Depends(get_current_claims),
    _auth: AccessTokenClaims = Depends(require_permissions(Permission.OTP_MANAGE)),
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> UserProfileResponse:
    result = await use_cases.verify_otp.execute(
        tenant_id=claims.tenant_id,
        user_id=claims.subject,
        challenge_id=payload.challenge_id,
        code=payload.code,
    )
    return UserProfileResponse.model_validate(result)


@router.get("/me", response_model=UserProfileResponse)
async def me(
    user: UserProfile = Depends(get_current_user),
    _auth: AccessTokenClaims = Depends(require_permissions(Permission.PROFILE_READ)),
) -> UserProfileResponse:
    return UserProfileResponse.model_validate(user)


@router.get("/users", response_model=UserListResponse)
async def list_users(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    claims: AccessTokenClaims = Depends(require_permissions(Permission.USERS_READ)),
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> UserListResponse:
    """Lists only users in the caller's tenant, enforced by RBAC and row-level security."""
    result = await use_cases.list_users.execute(
        tenant_id=claims.tenant_id, page=page, page_size=page_size
    )
    return UserListResponse(
        items=[UserProfileResponse.model_validate(i) for i in result.items],
        total_count=result.total_count,
        page=result.page,
        page_size=result.page_size,
        total_pages=result.total_pages,
    )


@router.get("/users/{user_id}", response_model=UserProfileResponse)
async def get_user(
    user_id: uuid.UUID,
    claims: AccessTokenClaims = Depends(require_permissions(Permission.USERS_READ)),
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> UserProfileResponse:
    """Same-tenant profile lookup; other tenants' IDs yield 404 (no enumeration)."""
    result = await use_cases.get_profile.execute(tenant_id=claims.tenant_id, user_id=user_id)
    return UserProfileResponse.model_validate(result)


@router.get("/admin/tenants", response_model=TenantListResponse)
async def list_tenants(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _admin: AccessTokenClaims = Depends(require_permissions(Permission.TENANTS_READ)),
    use_cases: IdentityUseCases = Depends(get_identity_use_cases),
) -> TenantListResponse:
    result = await use_cases.list_tenants.execute(page=page, page_size=page_size)
    return TenantListResponse(
        items=[TenantSummaryResponse.model_validate(i) for i in result.items.items],
        total_count=result.items.total_count,
        page=result.items.page,
        page_size=result.items.page_size,
        total_pages=result.items.total_pages,
    )
