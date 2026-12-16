from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from perichain.api.schemas.common import ErrorBody, ErrorDetail, ErrorResponse
from perichain.application.common.context import (
    SCOPE_PLATFORM,
    SCOPE_SYSTEM,
    SCOPE_TENANT,
    RequestContextTokens,
    bind_request_context,
    restore_request_context,
)
from perichain.application.ports.identity import AccessTokenClaims, ITokenService
from perichain.domain.common.exceptions import AuthBackendUnavailableException, DomainException
from perichain.domain.identity.models import UserRole

CORRELATION_ID_HEADER = "X-Correlation-ID"


class TenantContextMiddleware(BaseHTTPMiddleware):
    """Authenticates non-public requests and binds tenant/user context per request.

    Every downstream repository reads the tenant from this request-scoped context,
    which is why unauthenticated requests can never reach tenant-owned data.
    """

    def __init__(
        self,
        app: object,
        *,
        token_service: ITokenService,
        public_paths: frozenset[str],
        onboarding_allowed_prefixes: tuple[str, ...] = (),
    ) -> None:
        super().__init__(app)  # type: ignore[arg-type]
        self._tokens = token_service
        self._public_paths = public_paths
        # Fail closed: with no prefixes, an onboarding token reaches nothing.
        self._onboarding_allowed = onboarding_allowed_prefixes

    async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        correlation_id = str(getattr(request.state, "correlation_id", ""))
        is_public = request.url.path in self._public_paths
        scope = SCOPE_SYSTEM if is_public else SCOPE_TENANT
        context_tokens: list[RequestContextTokens] = [
            bind_request_context(correlation_id=correlation_id, scope=scope)
        ]
        request.state.scope = scope

        try:
            if not is_public:
                header = request.headers.get("Authorization", "")
                if not header.startswith("Bearer ") or not header[7:].strip():
                    return self._error(request, "UNAUTHENTICATED", "Authentication is required.", 401)

                try:
                    claims = await self._tokens.decode_access_token(header[7:].strip())
                except AuthBackendUnavailableException as exc:
                    # Fail closed: cannot verify revocation, so do not let the request in.
                    return self._error(request, exc.code, exc.message, 503)
                except DomainException as exc:
                    return self._error(request, exc.code, exc.message, 401)

                # A user awaiting approval holds an onboarding token: it may only verify
                # contacts and complete onboarding, never reach business routes.
                if claims.scope == "onboarding" and not request.url.path.startswith(
                    self._onboarding_allowed
                ):
                    return self._error(
                        request,
                        "ONBOARDING_REQUIRED",
                        "Complete onboarding and wait for approval to use this endpoint.",
                        403,
                        issue="Account is awaiting approval.",
                    )

                if claims.role == UserRole.PLATFORM_ADMIN.value:
                    scope = SCOPE_PLATFORM
                request.state.scope = scope
                context_tokens.append(
                    bind_request_context(
                        correlation_id=correlation_id,
                        tenant_id=claims.tenant_id,
                        user_id=claims.subject,
                        user_role=claims.role,
                        scope=scope,
                    )
                )
                self._attach_claims(request, claims)

            return await call_next(request)
        finally:
            for tokens in reversed(context_tokens):
                restore_request_context(tokens)

    @staticmethod
    def _attach_claims(request: Request, claims: AccessTokenClaims) -> None:
        request.state.claims = claims
        request.state.tenant_id = claims.tenant_id
        request.state.user_id = claims.subject
        request.state.user_role = claims.role

    @staticmethod
    def _error(
        request: Request,
        code: str,
        message: str,
        status_code: int,
        issue: str = "Valid bearer token required.",
    ) -> JSONResponse:
        payload = ErrorResponse(
            error=ErrorBody(
                code=code,
                message=message,
                correlation_id=str(getattr(request.state, "correlation_id", "")),
                timestamp=datetime.now(UTC),
                details=[ErrorDetail(field="authorization", issue=issue)],
            )
        )
        headers = {"WWW-Authenticate": "Bearer"} if status_code == 401 else None
        return JSONResponse(
            status_code=status_code, content=payload.model_dump(mode="json"), headers=headers
        )
