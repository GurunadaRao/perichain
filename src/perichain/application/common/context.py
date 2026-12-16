from __future__ import annotations

import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass

# Request-scoped context. Lives in the application layer so that the domain layer
# remains completely free of framework and transport concerns.
correlation_id_var: ContextVar[str] = ContextVar("perichain_correlation_id", default="")
tenant_id_var: ContextVar[uuid.UUID | None] = ContextVar("perichain_tenant_id", default=None)
user_id_var: ContextVar[uuid.UUID | None] = ContextVar("perichain_user_id", default=None)
user_role_var: ContextVar[str] = ContextVar("perichain_user_role", default="")

# Database row-level-security scope:
#   tenant   -> authenticated tenant user (default, least privilege)
#   platform -> trusted platform administrator (cross-tenant read)
#   system   -> public identity workflows (register/login/refresh only)
request_scope_var: ContextVar[str] = ContextVar("perichain_request_scope", default="tenant")

SCOPE_TENANT = "tenant"
SCOPE_PLATFORM = "platform"
SCOPE_SYSTEM = "system"
SCOPE_WORKER = "worker"  # set only by the worker process; read-only except its own tables


@dataclass(frozen=True, slots=True)
class RequestContextTokens:
    """Tokens required to restore the previous context after a request completes."""

    correlation_id: Token[str]
    tenant_id: Token[uuid.UUID | None]
    user_id: Token[uuid.UUID | None]
    user_role: Token[str]
    scope: Token[str]


def bind_request_context(
    *,
    correlation_id: str,
    tenant_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    user_role: str = "",
    scope: str = "tenant",
) -> RequestContextTokens:
    """Binds identity context for the current async task (never global state)."""
    return RequestContextTokens(
        correlation_id=correlation_id_var.set(correlation_id),
        tenant_id=tenant_id_var.set(tenant_id),
        user_id=user_id_var.set(user_id),
        user_role=user_role_var.set(user_role),
        scope=request_scope_var.set(scope),
    )


def restore_request_context(tokens: RequestContextTokens) -> None:
    """Restores context after request completion, preventing cross-request leakage."""
    correlation_id_var.reset(tokens.correlation_id)
    tenant_id_var.reset(tokens.tenant_id)
    user_id_var.reset(tokens.user_id)
    user_role_var.reset(tokens.user_role)
    request_scope_var.reset(tokens.scope)


def current_tenant_id() -> uuid.UUID | None:
    return tenant_id_var.get()


def current_scope() -> str:
    return request_scope_var.get()


def current_correlation_id() -> str:
    return correlation_id_var.get()
