"""Forgot and reset password: works once, ends old sessions, reveals nothing."""

from __future__ import annotations

import httpx

from tests.helpers import REGISTER_PAYLOAD, register_payload

PASSWORD = REGISTER_PAYLOAD["password"]
V1 = "/api/v1/auth"
EMAIL = "rama@example.com"
NEW = "a-brand-new-passphrase"


async def _login(client: httpx.AsyncClient, password: str) -> httpx.Response:
    return await client.post(f"{V1}/login", json={"email": EMAIL, "password": password})


async def _forgot(client: httpx.AsyncClient, email: str = EMAIL) -> httpx.Response:
    return await client.post(f"{V1}/password/forgot", json={"email": email})


async def _reset(client: httpx.AsyncClient, code: str, email: str = EMAIL) -> httpx.Response:
    return await client.post(
        f"{V1}/password/reset", json={"email": email, "code": code, "new_password": NEW}
    )


async def test_reset_changes_the_password_and_ends_every_session(client: httpx.AsyncClient) -> None:
    await client.post(f"{V1}/register", json=register_payload())
    session = (await _login(client, PASSWORD)).json()
    code = (await _forgot(client)).json()["dev_code"]

    assert (await _reset(client, code)).status_code == 204
    assert (await _reset(client, code)).status_code == 400  # single use
    assert (await _login(client, PASSWORD)).status_code == 401
    assert (await _login(client, NEW)).status_code == 200
    old_refresh = await client.post(f"{V1}/refresh", json={"refresh_token": session["refresh_token"]})
    assert old_refresh.status_code == 401
    old_access = await client.post(
        f"{V1}/otp/send",
        json={"channel": "EMAIL"},
        headers={"Authorization": f"Bearer {session['access_token']}"},
    )
    assert old_access.status_code == 401


async def test_unknown_email_looks_the_same(client: httpx.AsyncClient) -> None:
    answer = await _forgot(client, "nobody@example.com")
    assert answer.status_code == 202 and answer.json()["dev_code"] is None
    assert (await _reset(client, "000000", "nobody@example.com")).status_code == 400


async def test_guessing_is_capped_even_with_the_right_code_afterwards(client: httpx.AsyncClient) -> None:
    await client.post(f"{V1}/register", json=register_payload())
    code = (await _forgot(client)).json()["dev_code"]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        assert (await _reset(client, wrong)).status_code == 400
    assert (await _reset(client, code)).status_code == 400
