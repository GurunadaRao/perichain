import pytest


@pytest.mark.asyncio
async def test_healthz_endpoint(client):
    response = await client.get("/healthz")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["app"] == "PeriChain"
    assert "x-correlation-id" in response.headers


@pytest.mark.asyncio
async def test_readyz_endpoint_with_in_memory_adapters(client):
    """Unit tests must not need Redis/Postgres: readiness reports skipped components."""
    response = await client.get("/readyz")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"
