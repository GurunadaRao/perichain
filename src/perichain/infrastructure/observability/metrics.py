from __future__ import annotations

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

# RED metrics. Low-cardinality labels only: never raw paths, tenant IDs or tokens.
HTTP_REQUESTS_TOTAL = Counter(
    "perichain_http_requests_total",
    "Total HTTP requests handled by the API.",
    ["method", "route", "status"],
)
HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "perichain_http_request_duration_seconds",
    "HTTP request duration in seconds.",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
RATE_LIMIT_REJECTIONS_TOTAL = Counter(
    "perichain_rate_limit_rejections_total",
    "Requests rejected by the edge rate limiter.",
    ["bucket"],
)


RATE_LIMITER_FALLBACK_TOTAL = Counter(
    "perichain_rate_limiter_fallback_total",
    "Requests handled while the primary rate limiter was unavailable.",
    ["bucket", "mode"],  # mode: local_limit (auth, enforced) | fail_open (other)
)


def observe_http_request(method: str, route: str, status_code: int, duration_seconds: float) -> None:
    HTTP_REQUESTS_TOTAL.labels(method=method, route=route, status=str(status_code)).inc()
    HTTP_REQUEST_DURATION_SECONDS.labels(method=method, route=route).observe(duration_seconds)


def render_metrics() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
