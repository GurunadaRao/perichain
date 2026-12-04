from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from perichain.api.schemas.common import ErrorDetail, build_error_response
from perichain.application.ports.rate_limiting import IRateLimiter
from perichain.infrastructure.config import Settings
from perichain.infrastructure.observability.logging import get_logger
from perichain.infrastructure.observability.metrics import RATE_LIMIT_REJECTIONS_TOTAL

_logger = get_logger("perichain.rate_limit")


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Per-client sliding-window rate limiting with standard quota headers."""

    def __init__(
        self,
        app: object,
        *,
        limiter: IRateLimiter,
        settings: Settings,
        exempt_paths: frozenset[str],
        auth_prefix: str,
    ) -> None:
        super().__init__(app)  # type: ignore[arg-type]
        self._limiter = limiter
        self._settings = settings
        self._exempt_paths = exempt_paths
        self._auth_prefix = auth_prefix

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        if not self._settings.RATE_LIMIT_ENABLED or path in self._exempt_paths:
            return await call_next(request)

        is_auth = path.startswith(self._auth_prefix)
        bucket = "auth" if is_auth else "default"
        limit = self._settings.RATE_LIMIT_AUTH_REQUESTS if is_auth else self._settings.RATE_LIMIT_REQUESTS
        window = self._settings.RATE_LIMIT_AUTH_WINDOW_SECONDS if is_auth else self._settings.RATE_LIMIT_WINDOW_SECONDS
        client_host = request.client.host if request.client else "unknown"
        key = f"{bucket}:{client_host}:{request.method}:{path}"

        try:
            decision = await self._limiter.acquire(key, limit=limit, window_seconds=window)
        except Exception as exc:
            # A limiter outage must not take down identity flows; readiness reports it.
            _logger.warning("rate_limiter_unavailable", error_type=type(exc).__name__)
            return await call_next(request)

        headers = {
            "X-RateLimit-Limit": str(decision.limit),
            "X-RateLimit-Remaining": str(decision.remaining),
            "X-RateLimit-Reset": str(decision.reset_at_epoch),
        }
        if not decision.allowed:
            RATE_LIMIT_REJECTIONS_TOTAL.labels(bucket=bucket).inc()
            return build_error_response(
                code="RATE_LIMIT_EXCEEDED",
                message="Too many requests. Please retry later.",
                correlation_id=str(getattr(request.state, "correlation_id", "")),
                status_code=429,
                details=[ErrorDetail(field="rate_limit", issue="Request quota exceeded.")],
                headers={**headers, "Retry-After": str(decision.retry_after_seconds)},
            )

        response = await call_next(request)
        response.headers.update(headers)
        return response
