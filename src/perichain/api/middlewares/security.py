"""Edge hardening middlewares (M1): security headers, body-size and time limits,
and proxy-aware client IP resolution.

Pure ASGI where the body or lifecycle must be controlled (streaming-safe); simple
``BaseHTTPMiddleware`` where only response headers change.
"""

from __future__ import annotations

import asyncio
import ipaddress
from collections.abc import Awaitable, Callable, Sequence

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from perichain.api.schemas.common import ErrorDetail, build_error_response

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

_SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "geolocation=(), camera=(), microphone=()",
    # JSON API: nothing should ever be framed, scripted or embedded from it.
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}
# Swagger UI needs scripts/styles, so the API-only CSP is skipped for docs routes.
_DOCS_PATHS = ("/docs", "/redoc")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Adds hardening headers to every response, and ``no-store`` on auth routes."""

    def __init__(self, app: ASGIApp, *, no_store_prefix: str) -> None:
        super().__init__(app)
        self._no_store_prefix = no_store_prefix

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        docs = request.url.path.startswith(_DOCS_PATHS)
        for name, value in _SECURITY_HEADERS.items():
            if docs and name == "Content-Security-Policy":
                continue
            response.headers.setdefault(name, value)
        if request.url.path.startswith(self._no_store_prefix):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
        return response


class _BodyTooLarge(Exception):
    """Raised inside the receive channel when a streamed body exceeds the limit."""


def _contains(exc: BaseException, kind: type[BaseException]) -> bool:
    if isinstance(exc, kind):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_contains(inner, kind) for inner in exc.exceptions)
    return False


class BodySizeLimitMiddleware:
    """Rejects oversized bodies with 413, including chunked uploads without a length.

    ``prefix_limits`` maps path prefixes to stricter limits (e.g. auth routes).
    """

    def __init__(
        self, app: ASGIApp, *, default_limit: int, prefix_limits: dict[str, int] | None = None
    ) -> None:
        self.app = app
        self._default = default_limit
        self._prefix_limits = prefix_limits or {}

    def _limit_for(self, path: str) -> int:
        for prefix, limit in self._prefix_limits.items():
            if path.startswith(prefix):
                return limit
        return self._default

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self._limit_for(scope["path"])
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            await self._reject(scope, receive, send, limit)
            return

        received = 0
        responded = False  # the app already started its own response
        rejected = False  # we sent the 413; drop whatever the app sends afterwards

        async def limited_receive() -> Message:
            nonlocal received, rejected
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # Answer now: frameworks (FastAPI) swallow errors raised while reading
                    # the body and would otherwise reply with their own 400.
                    if not responded and not rejected:
                        rejected = True
                        await self._reject(scope, receive, send, limit)
                    raise _BodyTooLarge
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal responded
            if rejected:
                return
            if message["type"] == "http.response.start":
                responded = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except BaseException as exc:
            # The overflow may surface wrapped in an ExceptionGroup (anyio task groups).
            if rejected and _contains(exc, _BodyTooLarge):
                return
            raise

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send, limit: int) -> None:
        response = build_error_response(
            code="PAYLOAD_TOO_LARGE",
            message="Request body is too large.",
            correlation_id=_correlation_id(scope),
            status_code=413,
            details=[ErrorDetail(field="body", issue=f"Maximum {limit} bytes.")],
        )
        await response(scope, receive, send)


class RequestTimeoutMiddleware(BaseHTTPMiddleware):
    """Bounds total handler time; slow requests get a 504 in the standard envelope."""

    def __init__(self, app: ASGIApp, *, timeout_seconds: float) -> None:
        super().__init__(app)
        self._timeout = timeout_seconds

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        try:
            return await asyncio.wait_for(call_next(request), timeout=self._timeout)
        except TimeoutError:
            return build_error_response(
                code="REQUEST_TIMEOUT",
                message="The request took too long to process.",
                correlation_id=str(getattr(request.state, "correlation_id", "")),
                status_code=504,
                details=[],
            )


def _correlation_id(scope: Scope) -> str:
    # request.state is backed by scope["state"], set by CorrelationIdMiddleware.
    return str(scope.get("state", {}).get("correlation_id", ""))


def resolve_client_ip(request: Request, trusted: Sequence[IPNetwork]) -> str:
    """Client IP for rate limiting.

    ``X-Forwarded-For`` is honoured only when the direct peer is a trusted proxy,
    and then the right-most address that is *not* a trusted proxy is used, so a
    client cannot spoof its key by sending its own header.
    """
    peer = request.client.host if request.client else "unknown"
    if not trusted or not _in_networks(peer, trusted):
        return peer
    forwarded = request.headers.get("x-forwarded-for", "")
    for candidate in reversed([part.strip() for part in forwarded.split(",") if part.strip()]):
        if _is_ip(candidate) and not _in_networks(candidate, trusted):
            return candidate
    return peer


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _in_networks(host: str, networks: Sequence[IPNetwork]) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(address in network for network in networks)
