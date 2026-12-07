"""Phase 1a: onboarding steps, enumeration parity and the onboarding-scope token."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from perichain.domain.identity.registration import OnboardingStep
from perichain.domain.identity.value_objects import EmailAddress
from perichain.infrastructure.bootstrap import AppServices
from tests.helpers import approve_user, register_payload, unique_phone

V1 = "/api/v1"
PASSWORD = "StrongPassword!234"


async def _register(client: httpx.AsyncClient, email: str = "rama@example.com", **kw: Any) -> dict:
    response = await client.post(f"{V1}/auth/register", json=register_payload(email=email, **kw))
    assert response.status_code == 201, response.text
    return dict(response.json())


async def _headers(client: httpx.AsyncClient, email: str = "rama@example.com") -> dict[str, str]:
    login = await client.post(f"{V1}/auth/login", json={"email": email, "password": PASSWORD})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def _verify(client: httpx.AsyncClient, headers: dict[str, str], channel: str) -> httpx.Response:
    sent = await client.post(f"{V1}/auth/otp/send", json={"channel": channel}, headers=headers)
    assert sent.status_code == 200, sent.text
    return await client.post(
        f"{V1}/auth/otp/verify",
        json={"challenge_id": sent.json()["challenge_id"], "code": sent.json()["dev_code"]},
        headers=headers,
    )


async def _status(client: httpx.AsyncClient, headers: dict[str, str]) -> dict:
    response = await client.get(f"{V1}/onboarding/status", headers=headers)
    assert response.status_code == 200, response.text
    return dict(response.json())


async def _contact(client: httpx.AsyncClient, headers: dict[str, str], phone: str) -> httpx.Response:
    return await client.post(f"{V1}/onboarding/contact", json={"phone_number": phone}, headers=headers)


@pytest.mark.asyncio
async def test_steps_run_in_order(client: httpx.AsyncClient) -> None:
    await _register(client, phone_number="+919812345678")
    headers = await _headers(client)
    assert (await _status(client, headers))["step"] == "STEP1_DONE"

    # Step 2 is refused until the email is verified, and nothing changes meanwhile.
    early = await _contact(client, headers, "+919812345678")
    assert early.status_code == 409
    assert early.json()["error"]["code"] == "ONBOARDING_STEP_INVALID"
    assert (await _status(client, headers))["step"] == "STEP1_DONE"

    assert (await _verify(client, headers, "EMAIL")).status_code == 200
    assert (await _status(client, headers))["step"] == "EMAIL_VERIFIED"

    confirmed = await _contact(client, headers, "09812345678")  # same number, other spelling
    assert confirmed.status_code == 200
    assert confirmed.json()["step"] == "CONTACT_DONE"

    assert (await _verify(client, headers, "PHONE")).status_code == 200
    final = await _status(client, headers)
    assert final["step"] == "PHONE_VERIFIED"
    assert final["email_verified"] and final["phone_verified"]
    assert final["submissions_remaining"] == 3


@pytest.mark.asyncio
async def test_verifying_contacts_does_not_activate_the_account(client: httpx.AsyncClient) -> None:
    await _register(client)
    headers = await _headers(client)
    await _verify(client, headers, "EMAIL")
    await _verify(client, headers, "PHONE")
    relogin = await client.post(
        f"{V1}/auth/login", json={"email": "rama@example.com", "password": PASSWORD}
    )
    user = relogin.json()["user"]
    assert user["verification_status"] == "PHONE_VERIFIED"
    assert user["status"] == "PENDING_VERIFICATION"  # only admin approval activates
    assert user["can_transact"] is False


@pytest.mark.asyncio
async def test_replacing_the_phone_resets_its_verification(client: httpx.AsyncClient) -> None:
    await _register(client, phone_number="+919812345678")
    headers = await _headers(client)
    await _verify(client, headers, "EMAIL")
    await _contact(client, headers, "+919812345678")
    await _verify(client, headers, "PHONE")
    assert (await _status(client, headers))["step"] == "PHONE_VERIFIED"

    replaced = await _contact(client, headers, "+919000000001")
    assert replaced.status_code == 200
    assert replaced.json()["step"] == "CONTACT_DONE"
    assert replaced.json()["phone_verified"] is False
    assert (await _verify(client, headers, "PHONE")).status_code == 200  # the new number
    assert (await _status(client, headers))["step"] == "PHONE_VERIFIED"


@pytest.mark.asyncio
async def test_contact_with_a_number_owned_by_someone_else_is_indistinguishable(
    client: httpx.AsyncClient,
) -> None:
    """A taken number gives the same response and the same later status as a free one."""
    owner_phone = unique_phone()
    await _register(client, "owner@example.com", tenant_name="Owner", phone_number=owner_phone)
    for email in ("a@example.com", "b@example.com"):
        await _register(client, email, tenant_name=email)
        headers = await _headers(client, email)
        await _verify(client, headers, "EMAIL")
        # a@ asks for the owner's number, b@ for an unused one.
        phone = owner_phone if email == "a@example.com" else unique_phone()
        response = await _contact(client, headers, phone)
        assert response.status_code == 200, response.text
        assert response.json() == {
            "step": "CONTACT_DONE",
            "email_verified": True,
            "phone_verified": False,
            "submissions_remaining": 3,
            "rejection_reason": None,
        }
        assert (await _status(client, headers))["step"] == "CONTACT_DONE"


@pytest.mark.asyncio
async def test_registering_with_a_taken_phone_or_email_looks_like_success(
    client: httpx.AsyncClient,
) -> None:
    first = await _register(client, "first@example.com", phone_number="+919812345678")
    for override in (
        {"email": "first@example.com", "phone_number": unique_phone()},  # taken email
        {"email": "second@example.com", "phone_number": "09812345678"},  # same phone, other spelling
    ):
        response = await client.post(f"{V1}/auth/register", json=register_payload(**override))
        assert response.status_code == 201, response.text
        body = response.json()
        assert body.keys() == first.keys()
        assert body["status"] == first["status"] == "PENDING_VERIFICATION"
        assert body["user_id"] != first["user_id"]
    # The colliding attempts created nothing: the second email cannot log in.
    ghost = await client.post(
        f"{V1}/auth/login", json={"email": "second@example.com", "password": PASSWORD}
    )
    assert ghost.status_code == 401


@pytest.mark.asyncio
async def test_approval_replaces_the_onboarding_token_with_a_full_one(
    client: httpx.AsyncClient, services: AppServices
) -> None:
    await _register(client)
    pending = await _headers(client)
    assert (await client.get(f"{V1}/auth/me", headers=pending)).status_code == 403

    await approve_user(services, "rama@example.com")
    assert (await client.get(f"{V1}/auth/me", headers=pending)).status_code == 403  # old token stays narrow
    assert (await client.get(f"{V1}/auth/me", headers=await _headers(client))).status_code == 200


@pytest.mark.asyncio
async def test_contact_is_refused_once_the_application_is_approved(
    client: httpx.AsyncClient, services: AppServices
) -> None:
    await _register(client)
    pending = await _headers(client)
    user = await services.user_repository_factory(None).get_by_email(  # type: ignore[arg-type]
        EmailAddress("rama@example.com")
    )
    assert user is not None
    applications = services.registration_repository_factory(None)  # type: ignore[arg-type]
    application = await applications.get_for_user(user.tenant_id, user.id)
    assert application is not None
    application.step = OnboardingStep.APPROVED  # Phase 1b adds the real approval
    await applications.save(application)

    response = await _contact(client, pending, "+919000000002")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ONBOARDING_STEP_INVALID"
