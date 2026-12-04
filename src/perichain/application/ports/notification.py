from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional


class INotificationChannel(ABC):
    """Abstract base class for notification channels.

    The Strategy pattern (per AGENTS.md OCP principle) allows interchangeable
    notification implementations without modifying high-level business logic.
    """

    @abstractmethod
    async def notify(self, *, correlation_id: str, tenant_id: str, message: str, subject: str | None = None) -> bool:
        """Send a notification.

        Returns True if the notification was sent successfully.
        """
        ...


@dataclass(frozen=True, slots=True)
class Notification:
    """Immutable notification data transfer object.

    Holds the data needed to send a notification across any channel.
    """
    correlation_id: str
    tenant_id: str
    message: str
    subject: str | None = None
    priority: str = "normal"  # normal, high, critical