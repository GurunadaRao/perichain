from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from perichain.infrastructure.config import settings
from perichain.infrastructure.database import models  # noqa: F401 - register tables
from perichain.infrastructure.database.base import Base

config = context.config
if config.config_file_name is not None:
    # Keep application loggers alive when migrations run inside the test process.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# A caller (e.g. the integration-test fixture) may inject a URL through
# ``Config.attributes["url"]``; otherwise the process-wide DATABASE_URL is used.
DATABASE_URL: str = config.attributes.get("url") or settings.DATABASE_URL
config.set_main_option("sqlalchemy.url", DATABASE_URL.replace("%", "%%"))
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_sync(connection: object) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def _run_async() -> None:
    engine = create_async_engine(DATABASE_URL)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run_sync)
            await connection.commit()
    finally:
        await engine.dispose()


def run_migrations_online() -> None:
    asyncio.run(_run_async())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
