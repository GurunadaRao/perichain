from __future__ import annotations

import hmac
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse, Response

from perichain.api.middlewares.correlation import CorrelationIdMiddleware
from perichain.api.middlewares.rate_limit import RateLimitMiddleware
from perichain.api.middlewares.request_logging import RequestLoggingMiddleware
from perichain.api.middlewares.security import (
    BodySizeLimitMiddleware,
    RequestTimeoutMiddleware,
    SecurityHeadersMiddleware,
)
from perichain.api.middlewares.tenant_context import TenantContextMiddleware
from perichain.api.schemas.common import ErrorBody, ErrorDetail, ErrorResponse, build_error_response
from perichain.api.v1.admin.router import router as admin_router
from perichain.api.v1.auth.router import router as auth_router
from perichain.api.v1.catalog.router import router as catalog_router
from perichain.api.v1.contracts.router import router as contracts_router
from perichain.api.v1.notifications.router import router as notifications_router
from perichain.api.v1.onboarding.router import router as onboarding_router
from perichain.api.v1.registry.router import router as registry_router
from perichain.api.v1.shipments.router import router as shipments_router
from perichain.api.v1.telemetry.router import router as telemetry_router
from perichain.domain.common.exceptions import (
    AccountSuspendedException,
    AuthBackendUnavailableException,
    AuthenticationException,
    CrossTenantViolationException,
    DomainException,
    EntityNotFoundException,
    InsufficientStockException,
    InvalidOTPException,
    InvalidStateTransitionException,
    InvariantViolationException,
    LoginLockedException,
    OnboardingStepInvalidException,
    OTPChallengeExpiredException,
    OTPChallengeLockedException,
    OTPDeliveryFailedException,
    PermissionDeniedException,
    RegistrationRejectedException,
    UnverifiedAccountException,
)
from perichain.infrastructure.bootstrap import AppServices, build_default_services
from perichain.infrastructure.config import settings
from perichain.infrastructure.database.engine import engine as db_engine
from perichain.infrastructure.observability.health import check_readiness
from perichain.infrastructure.observability.logging import configure_logging, get_logger
from perichain.infrastructure.observability.metrics import render_metrics

_logger = get_logger("perichain.errors")

# Status mapping is a registry, not a branch chain: new exceptions add one entry
# without modifying the handler (Open/Closed Principle).
ERROR_STATUS: dict[type[DomainException], int] = {
    EntityNotFoundException: status.HTTP_404_NOT_FOUND,
    InvalidStateTransitionException: status.HTTP_409_CONFLICT,
    InsufficientStockException: status.HTTP_409_CONFLICT,
    OnboardingStepInvalidException: status.HTTP_409_CONFLICT,
    CrossTenantViolationException: status.HTTP_403_FORBIDDEN,
    AuthenticationException: status.HTTP_401_UNAUTHORIZED,
    UnverifiedAccountException: status.HTTP_403_FORBIDDEN,
    AccountSuspendedException: status.HTTP_403_FORBIDDEN,
    PermissionDeniedException: status.HTTP_403_FORBIDDEN,
    OTPChallengeLockedException: status.HTTP_429_TOO_MANY_REQUESTS,
    LoginLockedException: status.HTTP_429_TOO_MANY_REQUESTS,
    AuthBackendUnavailableException: status.HTTP_503_SERVICE_UNAVAILABLE,
    OTPDeliveryFailedException: status.HTTP_503_SERVICE_UNAVAILABLE,
    InvariantViolationException: status.HTTP_400_BAD_REQUEST,
    RegistrationRejectedException: status.HTTP_400_BAD_REQUEST,
    InvalidOTPException: status.HTTP_400_BAD_REQUEST,
    OTPChallengeExpiredException: status.HTTP_400_BAD_REQUEST,
}

PUBLIC_BASE_PATHS = frozenset({"/healthz", "/readyz", "/metrics", "/docs", "/redoc", "/openapi.json"})


def _resolve_status(exc: DomainException) -> int:
    for klass in type(exc).__mro__:
        if klass in ERROR_STATUS:
            return ERROR_STATUS[klass]
    return status.HTTP_400_BAD_REQUEST


def _envelope(
    *,
    correlation_id: str,
    code: str,
    message: str,
    details: list[ErrorDetail] | None = None,
) -> JSONResponse:
    payload = ErrorResponse(
        error=ErrorBody(
            code=code,
            message=message,
            correlation_id=correlation_id,
            timestamp=datetime.now(UTC),
            details=details or [],
        )
    )
    return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content=payload.model_dump(mode="json"))


def _correlation_id(request: Request) -> str:
    return str(getattr(request.state, "correlation_id", str(uuid.uuid4())))


def create_app(services: AppServices | None = None) -> FastAPI:
    """Application factory; adapters are injected, never constructed in routers."""
    runtime = services or build_default_services(settings)
    # Use the injected settings everywhere so tests and alternate wirings behave
    # identically to the process-global default.
    cfg = runtime.settings
    configure_logging(cfg)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        # Graceful shutdown: release Redis clients and the DB pool.
        await runtime.close()
        if runtime.uses_database:
            await db_engine.dispose()

    app = FastAPI(
        title=cfg.APP_NAME,
        version="0.1.0",
        description="Multi-Tenant Perishable Supply-Chain Control Tower (ISO/IEC/IEEE 29148)",
        # API documentation is an attack-surface map: closed in staging/production.
        docs_url=None if cfg.is_hardened else "/docs",
        redoc_url=None if cfg.is_hardened else "/redoc",
        openapi_url=None if cfg.is_hardened else "/openapi.json",
        lifespan=lifespan,
    )
    app.state.services = runtime

    prefix = cfg.API_V1_PREFIX
    public_paths = set(PUBLIC_BASE_PATHS)
    for path in (
        f"{prefix}/auth/register",
        f"{prefix}/auth/login",
        f"{prefix}/auth/refresh",
        f"{prefix}/auth/password/forgot",
        f"{prefix}/auth/password/reset",
    ):
        public_paths.add(path)
        public_paths.add(f"{path}/")

    # Starlette executes the LAST added middleware first, so the list below is
    # innermost -> outermost. Effective request order:
    #   Correlation -> SecurityHeaders -> Logging -> TrustedHost -> CORS ->
    #   BodySize -> Timeout -> RateLimit -> TenantContext -> routes
    # Correlation is outermost so every layer (even rejections) has a request id and
    # every response gets security headers; CORS precedes auth because preflight
    # requests carry no credentials; logging wraps auth so it sees auth outcomes.
    app.add_middleware(
        TenantContextMiddleware,
        token_service=runtime.token_service,
        public_paths=frozenset(public_paths),
        # All an onboarding token may reach: onboarding, OTP, and ending its session.
        onboarding_allowed_prefixes=(
            f"{prefix}/onboarding/",
            f"{prefix}/auth/otp/",
            f"{prefix}/auth/logout",
        ),
    )
    app.add_middleware(
        RateLimitMiddleware,
        limiter=runtime.rate_limiter,
        settings=cfg,
        exempt_paths=frozenset(PUBLIC_BASE_PATHS),
        auth_prefix=(f"{prefix}/auth", f"{prefix}/onboarding"),
    )
    app.add_middleware(RequestTimeoutMiddleware, timeout_seconds=cfg.REQUEST_TIMEOUT_SECONDS)
    app.add_middleware(
        BodySizeLimitMiddleware,
        default_limit=cfg.MAX_REQUEST_BODY_BYTES,
        prefix_limits={f"{prefix}/auth": cfg.MAX_AUTH_BODY_BYTES},
    )
    if cfg.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.cors_origins,
            allow_credentials=False,  # tokens travel in the Authorization header
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Correlation-ID"],
            expose_headers=["X-Correlation-ID", "Retry-After", "X-RateLimit-Remaining"],
            max_age=600,
        )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=cfg.allowed_hosts)
    app.add_middleware(RequestLoggingMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, no_store_prefix=f"{prefix}/auth")
    app.add_middleware(CorrelationIdMiddleware)

    @app.exception_handler(DomainException)
    async def domain_exception_handler(request: Request, exc: DomainException) -> JSONResponse:
        response = _envelope(
            correlation_id=_correlation_id(request),
            code=exc.code,
            message=exc.message,
            details=[ErrorDetail(field=d.get("field"), issue=d.get("issue", str(d))) for d in exc.details],
        )
        response.status_code = _resolve_status(exc)
        if response.status_code == 401:
            response.headers["WWW-Authenticate"] = "Bearer"
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            ErrorDetail(
                field=".".join(str(part) for part in error.get("loc", ()) if part != "body") or "body",
                issue=f"Invalid value ({error.get('type', 'validation_error')}).",
            )
            for error in exc.errors()
        ]
        response = _envelope(
            correlation_id=_correlation_id(request),
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            details=details,
        )
        response.status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
        return response

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        _logger.exception("unhandled_error", error_type=type(exc).__name__)
        response = _envelope(
            correlation_id=_correlation_id(request),
            code="INTERNAL_ERROR",
            message="An unexpected error occurred.",
        )
        response.status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
        return response

    app.include_router(auth_router, prefix=prefix)
    app.include_router(onboarding_router, prefix=prefix)
    app.include_router(admin_router, prefix=prefix)
    app.include_router(registry_router, prefix=prefix)
    app.include_router(contracts_router, prefix=prefix)
    app.include_router(shipments_router, prefix=prefix)
    app.include_router(notifications_router, prefix=prefix)
    app.include_router(catalog_router, prefix=prefix)
    app.include_router(telemetry_router, prefix=prefix)

    @app.get("/healthz", tags=["Observability"])
    async def healthz() -> dict[str, str]:
        """Shallow liveness probe."""
        return {"status": "ok", "app": cfg.APP_NAME, "env": cfg.APP_ENV}

    @app.get("/readyz", tags=["Observability"])
    async def readyz() -> Response:
        """Deep readiness probe for every dependency used by the active wiring."""
        status_code, payload = await check_readiness(runtime, runtime.settings)
        return JSONResponse(status_code=status_code, content=payload)

    @app.get("/metrics", include_in_schema=False, tags=["Observability"])
    async def metrics(request: Request) -> Response:
        """Prometheus exposition endpoint (RED metrics + rate-limit rejections).

        Protected by a scrape token when one is configured (mandatory when hardened).
        """
        if cfg.METRICS_TOKEN:
            supplied = request.headers.get("authorization", "").removeprefix("Bearer ")
            if not hmac.compare_digest(supplied.encode(), cfg.METRICS_TOKEN.encode()):
                return build_error_response(
                    code="AUTHENTICATION_REQUIRED",
                    message="Metrics scrape token required.",
                    correlation_id=_correlation_id(request),
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    details=[],
                    headers={"WWW-Authenticate": "Bearer"},
                )
        payload, content_type = render_metrics()
        return Response(content=payload, media_type=content_type)

    return app


_default_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    """Lazy ``perichain.api.main:app`` so importing the module builds no services.

    Prefer ``uvicorn --factory perichain.api.main:create_app``; this keeps the
    classic ``main:app`` target working without import-time side effects.
    """
    global _default_app
    if name != "app":
        raise AttributeError(name)
    if _default_app is None:
        _default_app = create_app()
    return _default_app
