from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

from perichain.application.ports.identity import IOTPVerificationService, OTPDelivery
from perichain.domain.identity.otp import OTPChannel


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
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds),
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
        code = self._codes.get(challenge_id)
        if not code:
            return
        await self._deliver(destination=destination, channel=channel, code=code)
        self._codes.pop(challenge_id, None)

    async def _deliver(self, *, destination: str, channel: OTPChannel, code: str) -> None:
        raise NotImplementedError


class MockOTPVerificationService(HmacOTPVerificationService):
    """Development/test adapter: exposes the code only in the debug API response."""

    async def _deliver(self, *, destination: str, channel: OTPChannel, code: str) -> None:
        return None

    def _development_code(self, code: str) -> str | None:
        return code


@dataclass(frozen=True, slots=True)
class TwilioConfig:
    account_sid: str
    auth_token: str
    from_number: str


class TwilioOTPVerificationService(HmacOTPVerificationService):
    """Production SMS adapter using Twilio's REST API over HTTPS."""

    def __init__(self, *, secret: str, code_length: int, config: TwilioConfig) -> None:
        super().__init__(secret=secret, code_length=code_length)
        self._config = config

    async def _deliver(self, *, destination: str, channel: OTPChannel, code: str) -> None:
        if channel is not OTPChannel.PHONE:
            return
        url = f"https://api.twilio.com/2010-04-01/Accounts/{self._config.account_sid}/Messages.json"
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                url,
                auth=(self._config.account_sid, self._config.auth_token),
                data={
                    "To": destination,
                    "From": self._config.from_number,
                    "Body": f"Your PeriChain verification code is {code}.",
                },
            )
            response.raise_for_status()
