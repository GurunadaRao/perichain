"""Phase 1b: business details, admin approval and rejection (in-memory wiring)."""

from __future__ import annotations

import httpx
import pytest

from perichain.infrastructure.bootstrap import AppServices
from tests.helpers import (
    ADMIN_EMAIL,
    ADMIN_PASSWORD,
    provision_admin,
    register_payload,
    unique_phone,
)

V1 = "/api/v1"
PASSWORD = "StrongPassword!234"
GSTIN = "27AAPFU0939F1ZV"

DETAILS = {
    "legal_name": "Rama Strawberry Growers",
    "land_identifier": "AP-WG-0042",
    "address_line": "Plot 4, Bhimavaram Road",
    "pin_code": "534201",
    "state": "Andhra Pradesh",
}


async def _headers(client: httpx.AsyncClient, email: str, password: str = PASSWORD) -> dict[str, str]:
    login = await client.post(f"{V1}/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def _verify(client: httpx.AsyncClient, headers: dict[str, str], channel: str) -> None:
    sent = await client.post(f"{V1}/auth/otp/send", json={"channel": channel}, headers=headers)
    done = await client.post(
        f"{V1}/auth/otp/verify",
        json={"challenge_id": sent.json()["challenge_id"], "code": sent.json()["dev_code"]},
        headers=headers,
    )
    assert done.status_code == 200, done.text


async def _phone_verified(
    client: httpx.AsyncClient, email: str = "rama@example.com", role: str = "FARMER"
) -> dict[str, str]:
    """Registers and takes a user through steps 1 and 2."""
    phone = unique_phone()
    response = await client.post(
        f"{V1}/auth/register",
        json=register_payload(email=email, tenant_name=email, role=role, phone_number=phone),
    )
    assert response.status_code == 201, response.text
    headers = await _headers(client, email)
    await _verify(client, headers, "EMAIL")
    await client.post(f"{V1}/onboarding/contact", json={"phone_number": phone}, headers=headers)
    await _verify(client, headers, "PHONE")
    return headers


async def _admin(client: httpx.AsyncClient, services: AppServices) -> dict[str, str]:
    await provision_admin(services)
    return await _headers(client, ADMIN_EMAIL, ADMIN_PASSWORD)


async def _queue(client: httpx.AsyncClient, admin: dict[str, str]) -> list[dict]:
    response = await client.get(f"{V1}/admin/registrations", headers=admin)
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


@pytest.mark.asyncio
async def test_details_cannot_be_sent_before_the_phone_is_verified(client: httpx.AsyncClient) -> None:
    await client.post(f"{V1}/auth/register", json=register_payload())
    headers = await _headers(client, "rama@example.com")
    response = await client.post(f"{V1}/onboarding/designation", json=DETAILS, headers=headers)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ONBOARDING_STEP_INVALID"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "bad"),
    [
        ("FARMER", {"land_identifier": None}),
        ("FARMER", {"pin_code": "12345"}),
        ("DISTRIBUTOR", {"gstin": None}),
        ("DISTRIBUTOR", {"gstin": "NOT-A-GSTIN-0000"}),
    ],
)
async def test_invalid_details_are_refused_and_do_not_use_a_submission(
    client: httpx.AsyncClient, role: str, bad: dict
) -> None:
    headers = await _phone_verified(client, role=role)
    good = {**DETAILS, "gstin": GSTIN} if role != "FARMER" else dict(DETAILS)
    if role != "FARMER":
        good.pop("land_identifier")
    response = await client.post(
        f"{V1}/onboarding/designation", json={**good, **bad}, headers=headers
    )
    assert response.status_code in (400, 422), response.text
    status = await client.get(f"{V1}/onboarding/status", headers=headers)
    assert status.json()["step"] == "PHONE_VERIFIED"
    assert status.json()["submissions_remaining"] == 3


@pytest.mark.asyncio
async def test_submit_review_and_approve(client: httpx.AsyncClient, services: AppServices) -> None:
    farmer = await _phone_verified(client)
    submitted = await client.post(f"{V1}/onboarding/designation", json=DETAILS, headers=farmer)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["step"] == "SUBMITTED"
    assert submitted.json()["submissions_remaining"] == 2

    admin = await _admin(client, services)
    queue = await _queue(client, admin)
    assert len(queue) == 1
    item = queue[0]
    assert item["legal_name"] == DETAILS["legal_name"]
    assert item["land_identifier"] == DETAILS["land_identifier"]
    assert item["gstin"] is None and item["role"] == "FARMER"

    approved = await client.post(
        f"{V1}/admin/registrations/{item['application_id']}/approve", headers=admin
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["step"] == "APPROVED"
    assert await _queue(client, admin) == []

    # The old onboarding token stays narrow; a fresh login carries a full, active account.
    assert (await client.get(f"{V1}/auth/me", headers=farmer)).status_code == 403
    me = await client.get(f"{V1}/auth/me", headers=await _headers(client, "rama@example.com"))
    assert me.status_code == 200
    assert me.json()["status"] == "ACTIVE"
    assert me.json()["verification_status"] == "KYC_VERIFIED"
    assert me.json()["can_transact"] is True

    again = await client.post(
        f"{V1}/admin/registrations/{item['application_id']}/approve", headers=admin
    )
    assert again.status_code == 409


@pytest.mark.asyncio
async def test_non_farmer_roles_give_a_gstin(client: httpx.AsyncClient, services: AppServices) -> None:
    headers = await _phone_verified(client, "dist@example.com", role="DISTRIBUTOR")
    details = {k: v for k, v in DETAILS.items() if k != "land_identifier"} | {"gstin": GSTIN.lower()}
    assert (
        await client.post(f"{V1}/onboarding/designation", json=details, headers=headers)
    ).status_code == 200
    item = (await _queue(client, await _admin(client, services)))[0]
    assert item["gstin"] == GSTIN and item["land_identifier"] is None


@pytest.mark.asyncio
async def test_rejection_returns_the_reason_and_resubmission_stops_at_three(
    client: httpx.AsyncClient, services: AppServices
) -> None:
    farmer = await _phone_verified(client)
    admin = await _admin(client, services)

    for attempt in (1, 2, 3):
        submitted = await client.post(f"{V1}/onboarding/designation", json=DETAILS, headers=farmer)
        assert submitted.status_code == 200, f"attempt {attempt}: {submitted.text}"
        application_id = (await _queue(client, admin))[0]["application_id"]
        rejected = await client.post(
            f"{V1}/admin/registrations/{application_id}/reject",
            json={"reason": f"Land record unreadable ({attempt})"},
            headers=admin,
        )
        assert rejected.status_code == 200, rejected.text
        status = (await client.get(f"{V1}/onboarding/status", headers=farmer)).json()
        assert status["step"] == "PHONE_VERIFIED"
        assert status["rejection_reason"] == f"Land record unreadable ({attempt})"
        assert status["submissions_remaining"] == 3 - attempt

    fourth = await client.post(f"{V1}/onboarding/designation", json=DETAILS, headers=farmer)
    assert fourth.status_code == 409
    assert fourth.json()["error"]["code"] == "ONBOARDING_STEP_INVALID"
    # A rejected user is not activated.
    relogin = await client.post(
        f"{V1}/auth/login", json={"email": "rama@example.com", "password": PASSWORD}
    )
    assert relogin.json()["user"]["status"] == "PENDING_VERIFICATION"


@pytest.mark.asyncio
async def test_only_a_submitted_application_can_be_decided(
    client: httpx.AsyncClient, services: AppServices
) -> None:
    await _phone_verified(client)
    admin = await _admin(client, services)
    # Not submitted yet, so it is not in the queue; deciding it anyway must fail.
    assert await _queue(client, admin) == []
    users = services.user_repository_factory(None)  # type: ignore[arg-type]
    from perichain.domain.identity.value_objects import EmailAddress

    user = await users.get_by_email(EmailAddress("rama@example.com"))
    application = await services.registration_repository_factory(None).get_for_user(  # type: ignore[arg-type]
        user.tenant_id, user.id  # type: ignore[union-attr]
    )
    response = await client.post(
        f"{V1}/admin/registrations/{application.id}/approve", headers=admin  # type: ignore[union-attr]
    )
    assert response.status_code == 409
