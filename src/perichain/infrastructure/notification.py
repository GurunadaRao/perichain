from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from perichain.application.ports.notification import INotificationChannel, Notification


class InMemoryNotificationService(INotificationChannel):
    """In-memory notification service for testing and development.

    Stores notifications in memory with optional TTL. Useful for unit tests
    and development environments without external services.
    """

    def __init__(self, *, ttl_seconds: int | None = None) -> None:
        self._store: dict[str, tuple[str, datetime | None]] = {}
        self._ttl_seconds = ttl_seconds

    async def notify(self, *, correlation_id: str, tenant_id: str, message: str, subject: str | None = None) -> bool:
        """Store notification in memory."""
        notification_id = f"notif:{correlation_id}:{tenant_id}"
        now = datetime.now(timezone.utc)
        expires_at = None
        if self._ttl_seconds is not None:
            expires_at = now + __import__('datetime').timedelta(seconds=self._ttl_seconds)
        self._store[notification_id] = (message, expires_at)
        return True

    def get_notifications(self, tenant_id: str | None = None) -> list[dict]:
        """Retrieve stored notifications (for testing)."""
        result = []
        for key, (msg, expires_at) in self._store.items():
            if tenant_id and not key.endswith(f":{tenant_id}"):
                continue
            result.append({
                "id": key,
                "tenant_id": tenant_id or "unknown",
                "message": msg,
                "sent_at": key,
            })
        return result


class EmailNotificationService(INotificationChannel):
    """Email notification service for excursion alerts.

    Integrates with the existing system configuration. In production, this would
    connect to an SMTP server or transactional email service (SendGrid, AWS SES, etc.).
    """

    def __init__(self, *, smtp_host: str | None = None, smtp_port: int | None = None,
                 smtp_user: str | None = None, smtp_password: str | None = None,
                 from_address: str = "alerts@perichain.local") -> None:
        self._smtp_host = smtp_host
        self._smtp_port = smtp_port or 587
        self._smtp_user = smtp_user
        self._smtp_password = smtp_password
        self._from_address = from_address

    async def notify(self, *, correlation_id: str, tenant_id: str, message: str, subject: str | None = None) -> bool:
        """Send email notification for excursion alert.

        In production, this would send via SMTP/transactional email service.
        For now, we log the email content and return True.
        """
        subject = subject or f"Excursion Alert - Tenant {tenant_id}"
        # Simulate email sending - in production, use smtplib or service API
        print(f"\n=== EMAIL ALERT ===")
        print(f"To: {self._from_address}")
        print(f"Subject: {subject}")
        print(f"Correlation-ID: {correlation_id}")
        print(f"Tenant: {tenant_id}")
        print(f"Message: {message}")
        print(f"=====================\n")
        return True


class WebhookNotificationService(INotificationChannel):
    """Webhook notification service for excursion alerts.

    Sends POST requests to a configured webhook endpoint with excursion details.
    Integrates with external systems (Slack, PagerDuty, custom dashboards, etc.).
    """

    def __init__(self, *, webhook_url: str, timeout_seconds: float = 10.0,
                 headers: dict[str, str] | None = None) -> None:
        self._webhook_url = webhook_url
        self._timeout_seconds = timeout_seconds
        self._headers = headers or {"Content-Type": "application/json"}

    async def notify(self, *, correlation_id: str, tenant_id: str, message: str, subject: str | None = None) -> bool:
        """Send webhook notification for excursion alert.

        In production, this would use httpx/aiohttp to POST to the webhook URL.
        For now, we simulate the webhook call.
        """
        payload = {
            "correlation_id": correlation_id,
            "tenant_id": tenant_id,
            "message": message,
            "subject": subject or f"Excursion Alert",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        # Simulate webhook send - in production, use httpx.AsyncClient or requests
        print(f"\n=== WEBHOOK ALERT ===")
        print(f"URL: {self._webhook_url}")
        print(f"Payload: {json.dumps(payload, indent=2)}")
        print(f"===================\n")
        return True