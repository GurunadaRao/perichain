from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from perichain.application.common.context import current_scope, current_tenant_id
from perichain.infrastructure.config import settings

# Create async engine with robust connection pooling
engine: AsyncEngine = create_async_engine(
    settings.DATABASE_URL,
    echo=settings.APP_DEBUG,
    pool_size=20,
    max_overflow=10,
    pool_pre_ping=True,
)

# Async session factory
async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)

DbSessionProvider = Callable[[], AsyncGenerator[AsyncSession, None]]


async def apply_rls_context(
    session: AsyncSession, *, tenant_id: uuid.UUID | None, scope: str
) -> None:
    """Applies transaction-local tenant/scope settings used by RLS policies."""
    await session.execute(
        text(
            "SELECT set_config('app.tenant_id', :tenant_id, true), "
            "set_config('app.scope', :scope, true)"
        ),
        {"tenant_id": str(tenant_id) if tenant_id else "", "scope": scope},
    )


def make_db_session_provider(factory: async_sessionmaker[AsyncSession]) -> DbSessionProvider:
    """Builds a FastAPI dependency provider that applies RLS settings per transaction.

    ``set_config(..., true)`` scopes both values to the current transaction. The
    values originate from request-scoped ContextVars set by the auth middleware;
    a caller cannot influence them through headers or request bodies.
    """

    async def provider() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            try:
                await apply_rls_context(
                    session, tenant_id=current_tenant_id(), scope=current_scope()
                )
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    return provider


_default_db_session_provider = make_db_session_provider(async_session_factory)


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """Dependency provider yielding transactional, RLS-scoped database sessions."""
    async for session in _default_db_session_provider():
        yield session
