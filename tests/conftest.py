from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

# Must precede any perichain import: Settings requires APP_ENV (no default by design).
# "test" + debug enables the mock OTP adapter and dev_code, which the suite relies on.
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("APP_DEBUG", "true")
from types import SimpleNamespace

import httpx
import pytest
import redis.asyncio as redis
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

# Ensure 'src' is in pythonpath so `perichain.*` resolves in a source checkout.
src_path = str(Path(__file__).parent.parent / "src")
if src_path not in sys.path:
    sys.path.insert(0, src_path)

import asyncpg
from alembic import command
from alembic.config import Config

from perichain.api.dependencies.container import get_request_db_session
from perichain.api.main import create_app
from perichain.infrastructure.bootstrap import (
    AppServices,
    build_default_services,
    build_in_memory_services,
)
from perichain.infrastructure.config import Settings, settings
from perichain.infrastructure.database.engine import make_db_session_provider

TEST_DATABASE = "perichain_test_db"
TEST_REDIS_URL = "redis://localhost:6382/15"
REPO_ROOT = Path(__file__).parent.parent


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    cfg.attributes["url"] = database_url
    return cfg


def alembic_upgrade_head(database_url: str) -> None:
    """Builds the schema exactly as production does: ``alembic upgrade head``.

    Synchronous on purpose. ``migrations/env.py`` calls ``asyncio.run``, which cannot
    run inside a live event loop, so async callers use ``asyncio.to_thread``.
    """
    command.upgrade(_alembic_config(database_url), "head")


def alembic_downgrade(database_url: str, revision: str) -> None:
    command.downgrade(_alembic_config(database_url), revision)


@pytest.fixture
def services() -> AppServices:
    """Fresh set of in-memory adapters per test — no DB, Redis or network."""
    return build_in_memory_services()


@pytest.fixture
def app(services: AppServices):
    return create_app(services=services)


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as async_client:
        yield async_client


@pytest.fixture
async def db_env():
    """Real PostgreSQL + Redis environment with isolated schema for one test.

    Skips cleanly when Docker services are unavailable so the unit suite remains
    runnable without infrastructure.
    """
    source_url = make_url(settings.DATABASE_URL)
    admin_url = make_url(settings.DATABASE_ADMIN_URL)
    assert source_url.host and source_url.port and source_url.username
    assert admin_url.host and admin_url.port and admin_url.username
    try:
        admin = await asyncpg.connect(
            host=admin_url.host,
            port=admin_url.port,
            user=admin_url.username,
            password=admin_url.password or "",
            database="postgres",
            ssl=False,
        )
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"PostgreSQL container is unavailable: {exc}")

    try:
        exists = await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", TEST_DATABASE)
        if not exists:
            await admin.execute(f'CREATE DATABASE "{TEST_DATABASE}"')
        else:
            # A connection left by an earlier or parallel run holds locks that
            # deadlock the table drops below; evict it first.
            await admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = $1 AND pid <> pg_backend_pid()",
                TEST_DATABASE,
            )
    finally:
        await admin.close()

    # Reset any tables left by an earlier run as the admin role, then let the
    # runtime role create them so RLS FORCE policies apply to their owner.
    app_user = source_url.username.replace('"', '""')
    admin_test = await asyncpg.connect(
        host=admin_url.host,
        port=admin_url.port,
        user=admin_url.username,
        password=admin_url.password or "",
        database=TEST_DATABASE,
        ssl=False,
    )
    try:
        await admin_test.execute(
            """
            DO $reset$
            DECLARE table_name text;
            BEGIN
                FOR table_name IN SELECT tablename FROM pg_tables WHERE schemaname = 'public'
                LOOP
                    EXECUTE format('DROP TABLE IF EXISTS public.%I CASCADE', table_name);
                END LOOP;
            END
            $reset$;
            """
        )
        await admin_test.execute(
            f'GRANT USAGE, CREATE ON SCHEMA public TO "{app_user}"'
        )
    finally:
        await admin_test.close()

    test_url = source_url.set(database=TEST_DATABASE)
    engine = create_async_engine(test_url, echo=False, pool_pre_ping=True)
    try:
        # The previous step emptied the database, so this applies every migration
        # from scratch: tests exercise the real DDL and RLS, never ``create_all``.
        await asyncio.to_thread(
            alembic_upgrade_head, test_url.render_as_string(hide_password=False)
        )
    except Exception as exc:  # pragma: no cover - environment dependent
        await engine.dispose()
        pytest.skip(f"Could not prepare test database: {exc}")

    redis_client = redis.from_url(TEST_REDIS_URL, decode_responses=True)
    try:
        await redis_client.ping()
        await redis_client.flushdb()
    except Exception as exc:  # pragma: no cover - environment dependent
        await engine.dispose()
        await redis_client.aclose()
        pytest.skip(f"Redis container is unavailable: {exc}")

    cfg = Settings(
        APP_ENV="development",
        APP_DEBUG=True,
        DATABASE_URL=str(test_url),
        DATABASE_SYNC_URL=str(test_url.set(drivername="postgresql")),
        REDIS_URL=TEST_REDIS_URL,
        SECRET_KEY="test-only-secret-key-with-at-least-32-characters",
        MINIO_ACCESS_KEY="minioadmin",  # the docker-compose development credentials
        MINIO_SECRET_KEY="minioadmin",
    )
    services = build_default_services(cfg)
    session_factory = async_sessionmaker(
        bind=engine, expire_on_commit=False, autocommit=False, autoflush=False
    )
    app = create_app(services=services)
    app.dependency_overrides[get_request_db_session] = make_db_session_provider(session_factory)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )
    yield SimpleNamespace(
        app=app,
        client=client,
        services=services,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        settings=cfg,
    )

    await client.aclose()
    await services.close()
    await redis_client.aclose()
    await engine.dispose()


@pytest.fixture
async def db_client(db_env):
    yield db_env.client


@pytest.fixture
async def two_sessions(db_env):
    """Two independent connections for lock and concurrency tests (e.g. FOR UPDATE)."""
    async with db_env.session_factory() as first, db_env.session_factory() as second:
        yield first, second
