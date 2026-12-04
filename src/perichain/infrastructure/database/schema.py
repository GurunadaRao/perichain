from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine

from perichain.infrastructure.database.base import Base
from perichain.infrastructure.database.models import (  # noqa: F401 - register tables
    AuditEventModel,
    AuditSequenceModel,
    MatchCandidateModel,
    TenantModel,
    UserModel,
)
from perichain.infrastructure.database.rls import MATCHING_RLS_STATEMENTS, RLS_STATEMENTS

SYSTEM_TENANT_ID = "00000000-0000-0000-0000-000000000000"


def create_auth_schema_sync(connection: Connection) -> None:
    """Create identity tables, the system tenant and all RLS policies (idempotent).

    This is the single source of truth for the identity schema and is intentionally
    synchronous so it can be reused by both the async application bootstrap and
    Alembic revisions (which execute inside their own event loop/transaction).
    """
    Base.metadata.create_all(bind=connection)
    connection.execute(
        text(
            "INSERT INTO tenants (id, name, status, settings, created_at, updated_at) "
            f"VALUES ('{SYSTEM_TENANT_ID}', 'System', 'ACTIVE', '{{}}'::json, now(), now()) "
            "ON CONFLICT (id) DO NOTHING"
        )
    )
    for statement in RLS_STATEMENTS:
        connection.execute(text(statement))


def create_matching_schema_sync(connection: Connection) -> None:
    """Create the counterparty read model and its cross-tenant-safe RLS policy."""
    MatchCandidateModel.__table__.create(bind=connection, checkfirst=True)
    for statement in MATCHING_RLS_STATEMENTS:
        connection.execute(text(statement))


async def create_auth_schema(engine: AsyncEngine) -> None:
    """Async wrapper used by application/test bootstrap code."""
    async with engine.begin() as connection:
        await connection.run_sync(create_auth_schema_sync)
        await connection.run_sync(create_matching_schema_sync)
