"""Sends notification emails through the same Google Apps Script web app as the codes."""

from __future__ import annotations

from typing import Protocol

import httpx
import structlog

logger = structlog.get_logger(__name__)


class EmailError(Exception):
    """The message was not accepted. Carries the error type only: the text may hold a secret."""


class IEmailSender(Protocol):
    async def send(self, *, to: str, subject: str, text: str) -> None: ...


class AppsScriptEmailSender:
    def __init__(self, *, url: str, secret: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._url = url
        self._secret = secret
        self._transport = transport  # tests only

    async def send(self, *, to: str, subject: str, text: str) -> None:
        try:
            # Apps Script answers from a one-time redirect, and answers 200 even on failure.
            async with httpx.AsyncClient(
                timeout=10.0, follow_redirects=True, transport=self._transport
            ) as client:
                response = await client.post(
                    self._url, json={"secret": self._secret, "to": to, "subject": subject, "text": text}
                )
            response.raise_for_status()
            sent = response.json().get("ok") is True
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            raise EmailError(type(exc).__name__) from None
        if not sent:
            raise EmailError("Rejected")


class LoggingEmailSender:
    """Local and test runs, where no Apps Script is configured. Nothing leaves the machine."""

    async def send(self, *, to: str, subject: str, text: str) -> None:
        logger.info("email_not_sent_no_provider", subject=subject)
