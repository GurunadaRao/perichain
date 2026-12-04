from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy import text

from perichain.application.ports.identity import ICacheService
from perichain.infrastructure.bootstrap import AppServices
from perichain.infrastructure.config import Settings


def _component(status: str, detail: str = "") -> dict[str, str]:
    return {"status": status, "detail": detail}


async def _check_database() -> dict[str, str]:
    from perichain.infrastructure.database.engine import engine

    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        return _component("ok")
    except Exception as exc:  # no secrets or connection strings in the response
        return _component("unavailable", type(exc).__name__)


async def _check_cache(cache: ICacheService) -> dict[str, str]:
    try:
        return _component("ok") if await cache.ping() else _component("unavailable", "no_pong")
    except Exception as exc:
        return _component("unavailable", type(exc).__name__)


async def _check_minio(settings: Settings) -> dict[str, str]:
    endpoint = settings.MINIO_ENDPOINT.strip()
    if not endpoint:
        return _component("skipped", "not_configured")
    host, separator, port_text = endpoint.rpartition(":")
    if not separator or not port_text.isdigit():
        return _component("unavailable", "invalid_endpoint")
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, int(port_text)),
            timeout=settings.READINESS_TIMEOUT_SECONDS,
        )
        writer.close()
        await writer.wait_closed()
        return _component("ok")
    except Exception as exc:
        return _component("unavailable", type(exc).__name__)


async def check_readiness(services: AppServices, settings: Settings) -> tuple[int, dict[str, Any]]:
    """Checks every dependency used by the active wiring; in-memory wiring is skipped."""
    if services.uses_database:
        components = {
            "database": await _check_database(),
            "redis": await _check_cache(services.cache),
            "minio": await _check_minio(settings),
        }
    else:
        components = {name: _component("skipped", "in_memory_adapters") for name in ("database", "redis", "minio")}

    healthy = all(component["status"] in {"ok", "skipped"} for component in components.values())
    return (
        200 if healthy else 503,
        {"status": "ready" if healthy else "unavailable", "components": components},
    )
