"""Phase 2: geocoder, listing rules, and approval -> listing -> cross-tenant search."""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

from perichain.domain.catalog.matching import PRODUCT_CATEGORIES, category_vector
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.registry.listing import Listing
from perichain.infrastructure.bootstrap import AppServices
from perichain.infrastructure.geo.pin_centroids import PinCentroidGeocoder, india_coordinates
from tests.helpers import approve_user, register_payload, unique_phone
from tests.unit.test_registration_review import DETAILS, _admin, _headers, _phone_verified, _queue

V1 = "/api/v1"
SEARCH = {
    "product_category": "STRAWBERRY",
    "quantity_kg": 100.0,
    "country": "IN",
    "latitude": 16.54,
    "longitude": 81.52,
    "interest_vector": list(category_vector("STRAWBERRY")),
    "max_distance_km": 50.0,
    "limit": 10,
}
PRIVATE = ("Bhimavaram Road", "534201", "AP-WG-0042", "+91", "rama@example.com")


def test_known_pin_unknown_pin_and_other_country() -> None:
    geo = PinCentroidGeocoder()
    found = geo.lookup(country="IN", pin_code="534201")
    assert found is not None and abs(found.latitude - 16.5449) < 1e-6
    assert geo.lookup(country="IN", pin_code="999999") is None
    assert geo.lookup(country="US", pin_code="534201") is None


@pytest.mark.parametrize("lat_lon", [(0.0, 0.0), (51.5, -0.12), (28.6, 130.0), (float("nan"), 77.0)])
def test_coordinates_outside_india_or_null_island_are_rejected(lat_lon: tuple[float, float]) -> None:
    with pytest.raises(InvariantViolationException):
        india_coordinates(*lat_lon)


def test_category_vector_is_one_hot() -> None:
    vector = category_vector("grain")
    assert len(vector) == len(PRODUCT_CATEGORIES) and sum(vector) == 1.0
    assert vector[PRODUCT_CATEGORIES.index("GRAIN")] == 1.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"product_category": "GOLD", "available_kg": Decimal("5")},
        {"product_category": "GRAIN", "available_kg": Decimal("-1")},
        {"product_category": "GRAIN", "available_kg": Decimal("5"), "reserved_kg": Decimal("6")},
    ],
)
def test_listing_rejects_bad_quantities_and_unknown_products(kwargs: dict) -> None:
    import uuid

    with pytest.raises(InvariantViolationException):
        Listing(tenant_id=uuid.uuid4(), profile_id=uuid.uuid4(), **kwargs)


async def _approved_grower(client: httpx.AsyncClient, services: AppServices, details: dict) -> dict:
    farmer = await _phone_verified(client)
    assert (await client.post(f"{V1}/onboarding/designation", json=details, headers=farmer)).status_code == 200
    admin = await _admin(client, services)
    application = (await _queue(client, admin))[0]["application_id"]
    ok = await client.post(f"{V1}/admin/registrations/{application}/approve", headers=admin)
    assert ok.status_code == 200, ok.text
    return await _headers(client, "rama@example.com")  # fresh, full-scope token


async def _searcher(client: httpx.AsyncClient, services: AppServices) -> dict:
    await client.post(
        f"{V1}/auth/register",
        json=register_payload(email="buyer@example.com", tenant_name="Buyer", phone_number=unique_phone()),
    )
    await approve_user(services, "buyer@example.com")
    return await _headers(client, "buyer@example.com")


@pytest.mark.asyncio
async def test_approved_grower_is_found_by_another_tenant_and_leaks_nothing_private(
    client: httpx.AsyncClient, services: AppServices
) -> None:
    grower = await _approved_grower(client, services, DETAILS)
    assert (await client.get(f"{V1}/registry/profile", headers=grower)).json()["geocode_status"] == "OK"
    stock = await client.post(
        f"{V1}/registry/listings",
        json={"product_category": "strawberry", "available_kg": "750.5"},
        headers=grower,
    )
    assert stock.status_code == 200, stock.text

    buyer = await _searcher(client, services)
    found = await client.post(f"{V1}/catalog/match-demand", json=SEARCH, headers=buyer)
    assert found.status_code == 200, found.text
    items = found.json()["items"]
    assert [i["legal_name"] for i in items] == [DETAILS["legal_name"]]
    assert items[0]["available_kg"] == 750.5
    assert not any(secret in found.text for secret in PRIVATE)  # no address, PIN, land id, contact


@pytest.mark.asyncio
async def test_unknown_pin_is_approved_but_not_searchable(
    client: httpx.AsyncClient, services: AppServices
) -> None:
    grower = await _approved_grower(client, services, {**DETAILS, "pin_code": "999999"})
    profile = (await client.get(f"{V1}/registry/profile", headers=grower)).json()
    assert profile["status"] == "VERIFIED" and profile["geocode_status"] == "FAILED"
    await client.post(
        f"{V1}/registry/listings",
        json={"product_category": "STRAWBERRY", "available_kg": "100"},
        headers=grower,
    )
    buyer = await _searcher(client, services)
    assert (await client.post(f"{V1}/catalog/match-demand", json=SEARCH, headers=buyer)).json()["items"] == []

    # Fixing the PIN makes the same listing searchable without re-entering it.
    moved = await client.put(
        f"{V1}/registry/profile",
        json={"address_line": DETAILS["address_line"], "pin_code": "534201", "state": DETAILS["state"]},
        headers=grower,
    )
    assert moved.json()["geocode_status"] == "OK"
    assert len((await client.post(f"{V1}/catalog/match-demand", json=SEARCH, headers=buyer)).json()["items"]) == 1


@pytest.mark.asyncio
async def test_listings_need_an_approved_business_and_a_known_product(
    client: httpx.AsyncClient, services: AppServices
) -> None:
    pending = await _phone_verified(client, "pending@example.com")
    body = {"product_category": "STRAWBERRY", "available_kg": "10"}
    assert (await client.post(f"{V1}/registry/listings", json=body, headers=pending)).status_code == 403  # onboarding token

    grower = await _approved_grower(client, services, DETAILS)
    bad = await client.post(
        f"{V1}/registry/listings", json={**body, "product_category": "GOLD"}, headers=grower
    )
    assert bad.status_code == 400
    again = await client.post(f"{V1}/registry/listings", json={**body, "available_kg": "25"}, headers=grower)
    listed = (await client.get(f"{V1}/registry/listings", headers=grower)).json()
    assert again.status_code == 200 and [(i["product_category"], Decimal(i["available_kg"])) for i in listed] == [
        ("STRAWBERRY", Decimal("25"))
    ]
