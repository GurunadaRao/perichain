"""MSG91 and Apps Script adapters against a fake network: request shape and failure handling."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

from perichain.domain.common.exceptions import OTPDeliveryFailedException
from perichain.domain.identity.otp import OTPChannel
from perichain.infrastructure.security.otp_service import DeliveryConfig, Msg91AppsScriptOTPService

SCRIPT = "https://script.google.com/macros/s/x/exec"


def _service(handler) -> Msg91AppsScriptOTPService:
    return Msg91AppsScriptOTPService(
        secret="s" * 32,
        code_length=6,
        ttl_seconds=300,
        config=DeliveryConfig("key", "tmpl", SCRIPT, "shared"),
        transport=httpx.MockTransport(handler),
    )


async def _send(service: Msg91AppsScriptOTPService, channel: OTPChannel, to: str) -> None:
    challenge = uuid.uuid4()
    await service.issue_code(
        challenge_id=challenge, destination=to, channel=channel, code_length=6, ttl_seconds=300
    )
    await service.deliver(challenge_id=challenge, destination=to, channel=channel)


async def test_sms_goes_to_msg91_with_our_code() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"type": "success", "request_id": "r"})

    await _send(_service(handler), OTPChannel.PHONE, "+919876543210")
    (request,) = seen
    assert request.url.host == "control.msg91.com" and request.headers["authkey"] == "key"
    query = request.url.params
    assert query["mobile"] == "919876543210" and query["template_id"] == "tmpl"
    assert len(query["otp"]) == 6 and query["otp_expiry"] == "5"


async def test_email_goes_to_apps_script_and_follows_its_redirect() -> None:
    posted: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "script.google.com":
            posted.append(json.loads(request.content))
            return httpx.Response(302, headers={"Location": "https://script.googleusercontent.com/r"})
        return httpx.Response(200, json={"ok": True})

    await _send(_service(handler), OTPChannel.EMAIL, "rama@example.com")
    assert posted[0]["to"] == "rama@example.com" and posted[0]["secret"] == "shared"


@pytest.mark.parametrize(
    ("channel", "response"),
    [
        (OTPChannel.PHONE, httpx.Response(200, json={"type": "error", "message": "bad template"})),
        (OTPChannel.PHONE, httpx.Response(401, json={})),
        (OTPChannel.EMAIL, httpx.Response(200, json={"ok": False, "error": "forbidden"})),
        (OTPChannel.EMAIL, httpx.Response(200, text="<html>sign in</html>")),
    ],
)
async def test_a_refused_send_is_an_error(channel: OTPChannel, response: httpx.Response) -> None:
    with pytest.raises(OTPDeliveryFailedException):
        await _send(_service(lambda _request: response), channel, "+919876543210")
