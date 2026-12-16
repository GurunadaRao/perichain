"""Security telemetry adapters for ``ISecurityEvents``.

Structured log line + Prometheus counter per event. Never receives emails, passwords,
tokens or OTP codes (the port contract); callers pass coarse reasons only.
"""

from __future__ import annotations

from prometheus_client import Counter

from perichain.application.ports.identity import ISecurityEvents
from perichain.infrastructure.observability.logging import get_logger

AUTH_EVENTS_TOTAL = Counter(
    "perichain_auth_events_total",
    "Authentication security events (low-cardinality event names only).",
    ["event"],
)

_logger = get_logger("perichain.security")


class StructlogSecurityEvents(ISecurityEvents):
    def record(self, event: str, **fields: str | int | bool) -> None:
        AUTH_EVENTS_TOTAL.labels(event=event).inc()
        _logger.warning("security_event", security_event=event, **fields)


class RecordingSecurityEvents(ISecurityEvents):
    """In-memory twin for tests: keeps events so assertions can inspect them."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, str | int | bool]]] = []

    def record(self, event: str, **fields: str | int | bool) -> None:
        AUTH_EVENTS_TOTAL.labels(event=event).inc()
        self.events.append((event, dict(fields)))
