from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx

from perichain.application.ports.identity import IOTPVerificationService, OTPDelivery
from perichain.domain.common.exceptions import OTPDeliveryFailedException
from perichain.domain.identity.otp import OTPChannel
from perichain.infrastructure.observability.logging import get_logger

_logger = get_logger("perichain.otp")
# httpx logs request URLs at INFO, and MSG91 takes the phone number and code in the URL.
logging.getLogger("httpx").setLevel(logging.WARNING)


class HmacOTPVerificationService(IOTPVerificationService):
    """Issues and verifies codes using a peppered HMAC digest.

    Only the digest leaves this adapter. The plaintext is never persisted or logged.
    Concrete delivery channels override ``_deliver`` (Open/Closed Principle).
    """

    def __init__(self, *, secret: str, code_length: int) -> None:
        self._secret = secret.encode("utf-8")
        self._code_length = code_length
        # Ephemeral plaintext registry, kept inside the adapter and keyed by
        # challenge id. It is discarded immediately after successful delivery.
        self._codes: dict[uuid.UUID, str] = {}

    def _digest(self, code: str) -> str:
        return hmac.new(self._secret, code.encode("utf-8"), hashlib.sha256).hexdigest()

    async def issue_code(
        self,
        *,
        challenge_id: uuid.UUID,
        destination: str,
        channel: OTPChannel,
        code_length: int,
        ttl_seconds: int,
    ) -> OTPDelivery:
        length = code_length or self._code_length
        code = "".join(str(secrets.randbelow(10)) for _ in range(length))
        self._codes[challenge_id] = code
        return OTPDelivery(
            hashed_code=self._digest(code),
            expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
            provider_reference=f"{channel.value.lower()}-otp",
            dev_code=self._development_code(code),
        )

    def verify(self, hashed_code: str, provided_code: str) -> bool:
        if not provided_code.isdigit():
            return False
        # Constant-time comparison; no plaintext code is retained anywhere.
        return hmac.compare_digest(hashed_code, self._digest(provided_code))

    def _development_code(self, code: str) -> str | None:
        return None

    async def deliver(
        self, *, challenge_id: uuid.UUID, destination: str, channel: OTPChannel
    ) -> None:
        # Plaintext never crosses the application boundary; resolve it here from
        # the adapter's own ephemeral registry and discard it after delivery.
        code = self._codes.pop(challenge_id, None)
        if not code:
            return
        await self._deliver(destination=destination, channel=channel, code=code)

    async def _deliver(self, *, destination: str, channel: OTPChannel, code: str) -> None:
        raise NotImplementedError


class MockOTPVerificationService(HmacOTPVerificationService):
    """Development/test adapter: exposes the code only in the debug API response."""

    async def _deliver(self, *, destination: str, channel: OTPChannel, code: str) -> None:
        return None

    def _development_code(self, code: str) -> str | None:
        return code


@dataclass(frozen=True, slots=True)
class DeliveryConfig:
    msg91_auth_key: str = field(repr=False)
    msg91_template_id: str
    email_script_url: str
    email_script_secret: str = field(repr=False)


MSG91_OTP_URL = "https://control.msg91.com/api/v5/otp"


class Msg91AppsScriptOTPService(HmacOTPVerificationService):
    """Production delivery: SMS through MSG91, email through a Google Apps Script web app.

    The code is generated and verified here; both providers only carry it. Both answer
    HTTP 200 on failure, so the response body decides whether delivery happened.
    """

    def __init__(
        self,
        *,
        secret: str,
        code_length: int,
        ttl_seconds: int,
        config: DeliveryConfig,
        transport: httpx.AsyncBaseTransport | None = None,  # tests only
    ) -> None:
        super().__init__(secret=secret, code_length=code_length)
        self._config = config
        self._ttl_minutes = max(1, ttl_seconds // 60)
        self._transport = transport

    async def _deliver(self, *, destination: str, channel: OTPChannel, code: str) -> None:
        try:
            # follow_redirects: Apps Script serves its reply from a one-time redirect URL.
            async with httpx.AsyncClient(
                timeout=10.0, follow_redirects=True, transport=self._transport
            ) as client:
                if channel is OTPChannel.PHONE:
                    response = await client.post(
                        MSG91_OTP_URL,
                        headers={"authkey": self._config.msg91_auth_key},
                        params={
                            "template_id": self._config.msg91_template_id,
                            "mobile": destination.lstrip("+"),
                            "otp": code,
                            "otp_expiry": self._ttl_minutes,
                        },
                    )
                else:
                    response = await client.post(
                        self._config.email_script_url,
                        json={
                            "secret": self._config.email_script_secret,
                            "to": destination,
                            "subject": "Your PeriChain verification code",
                            "text": (
                                f"Your PeriChain verification code is {code}. "
                                f"It expires in {self._ttl_minutes} minutes. "
                                "If you did not ask for it, ignore this email."
                            ),
                        },
                    )
            response.raise_for_status()
            body = response.json()
            key, want = ("type", "success") if channel is OTPChannel.PHONE else ("ok", True)
            sent = body.get(key) == want
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            # Type only: the exception text holds the URL, which carries the code.
            _logger.warning("otp_delivery_failed", channel=channel.value, error_type=type(exc).__name__)
            raise OTPDeliveryFailedException() from None
        if not sent:
            reason = str(body.get("message") or body.get("error"))[:120]
            _logger.warning("otp_delivery_failed", channel=channel.value, reason=reason)
            raise OTPDeliveryFailedException()
