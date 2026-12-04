from __future__ import annotations

import logging

import structlog
from structlog.typing import FilteringBoundLogger

from perichain.application.common.context import (
    correlation_id_var,
    tenant_id_var,
    user_id_var,
    user_role_var,
)
from perichain.infrastructure.config import Settings

_configured = False


def configure_logging(settings: Settings) -> None:
    """Configures structured JSON logging once per process.

    Correlation, tenant, user and role are merged from ContextVars into every log
    record. No request bodies, headers, tokens or OTP codes are ever logged.
    """
    global _configured
    if _configured:
        return

    level = logging.getLevelName(settings.LOG_LEVEL.upper())
    if not isinstance(level, int):
        level = logging.INFO

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _inject_request_context,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
    _configured = True


def _inject_request_context(
    _logger: object, _method_name: str, event_dict: dict[str, object]
) -> dict[str, object]:
    correlation_id = correlation_id_var.get()
    tenant_id = tenant_id_var.get()
    user_id = user_id_var.get()
    role = user_role_var.get()
    if correlation_id:
        event_dict.setdefault("correlation_id", correlation_id)
    if tenant_id is not None:
        event_dict.setdefault("tenant_id", str(tenant_id))
    if user_id is not None:
        event_dict.setdefault("user_id", str(user_id))
    if role:
        event_dict.setdefault("role", role)
    return event_dict


def get_logger(name: str) -> FilteringBoundLogger:
    return structlog.get_logger(name)
