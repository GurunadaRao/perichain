from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from perichain.infrastructure.observability.logging import get_logger
from perichain.infrastructure.observability.metrics import observe_http_request

_logger = get_logger("perichain.http")


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """Emits one structured RED-style log line per request.

    Only route metadata is logged — never bodies, query strings, headers or tokens.
    """

    async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        started = time.perf_counter()
        response: Response | None = None
        try:
            response = await call_next(request)
            return response
        finally:
            elapsed = time.perf_counter() - started
            latency_ms = round(elapsed * 1000, 2)
            status_code = response.status_code if response else 500
            # Prefer the matched route template over the concrete path to keep
            # metric/log cardinality bounded (e.g. /users/{user_id}, not a UUID).
            route = getattr(request.scope.get("route"), "path", None) or request.url.path
            observe_http_request(request.method, route, status_code, elapsed)
            tenant_id = getattr(request.state, "tenant_id", None)
            user_id = getattr(request.state, "user_id", None)
            _logger.info(
                "http_request",
                # Read from request state (not contextvars): inner middleware may
                # already have restored them by the time this finally block runs.
                correlation_id=str(getattr(request.state, "correlation_id", "")),
                method=request.method,
                route=route,
                status_code=status_code,
                latency_ms=latency_ms,
                tenant_id=str(tenant_id) if tenant_id else None,
                user_id=str(user_id) if user_id else None,
            )
