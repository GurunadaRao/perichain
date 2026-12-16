from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import Enum
from typing import Any


class AuditAction(str, Enum):
    """Controlled vocabulary for security and business audit events."""

    USER_REGISTERED = "USER_REGISTERED"
    TENANT_CREATED = "TENANT_CREATED"
    OTP_ISSUED = "OTP_ISSUED"
    OTP_VERIFIED = "OTP_VERIFIED"
    OTP_VERIFICATION_FAILED = "OTP_VERIFICATION_FAILED"
    USER_LOGGED_IN = "USER_LOGGED_IN"
    LOGIN_FAILED = "LOGIN_FAILED"
    TOKEN_REFRESHED = "TOKEN_REFRESHED"
    TOKEN_REVOKED = "TOKEN_REVOKED"
    PASSWORD_RESET = "PASSWORD_RESET"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    CROSS_TENANT_ACCESS_DENIED = "CROSS_TENANT_ACCESS_DENIED"

    # Onboarding (Phase 1a/1b): step progress, then submit and the admin decision.
    ONBOARDING_STEP_COMPLETED = "ONBOARDING_STEP_COMPLETED"
    ONBOARDING_SUBMITTED = "ONBOARDING_SUBMITTED"
    ONBOARDING_APPROVED = "ONBOARDING_APPROVED"
    ONBOARDING_REJECTED = "ONBOARDING_REJECTED"
    PHONE_RELEASED = "PHONE_RELEASED"
    BUSINESS_SUSPENDED = "BUSINESS_SUSPENDED"
    BUSINESS_REINSTATED = "BUSINESS_REINSTATED"

    # Phase 3 — contract lifecycle and business social network. These actions are
    # deliberately part of the domain vocabulary so every use case emits the same
    # immutable, hash-chained record instead of inventing transport-specific logs.
    CONTRACT_CREATED = "CONTRACT_CREATED"
    CONTRACT_OFFERED = "CONTRACT_OFFERED"
    CONTRACT_ACCEPTED = "CONTRACT_ACCEPTED"
    CONTRACT_IN_TRANSIT = "CONTRACT_IN_TRANSIT"
    CONTRACT_DELIVERED = "CONTRACT_DELIVERED"
    CONTRACT_FULFILLED = "CONTRACT_FULFILLED"
    CONTRACT_BREACHED = "CONTRACT_BREACHED"
    CONTRACT_CANCELLED = "CONTRACT_CANCELLED"
    CONTRACT_STATE_CHANGED = "CONTRACT_STATE_CHANGED"
    CONTRACT_AMENDED = "CONTRACT_AMENDED"
    NETWORK_POST_CREATED = "NETWORK_POST_CREATED"


@dataclass(frozen=True, slots=True)
class AuditEvent:
    """Hash-chained immutable audit record.

    Each event embeds the hash of its predecessor, producing a tamper-evident ledger.
    Payloads are restricted to primitives and must be pre-redacted by the caller.
    """

    event_id: uuid.UUID
    tenant_id: uuid.UUID
    actor_user_id: uuid.UUID | None
    action: AuditAction
    entity_type: str
    entity_id: uuid.UUID | None
    correlation_id: str
    occurred_at: datetime
    previous_hash: str
    payload: Mapping[str, str | int | float | bool | None]
    hash: str
    sequence: int = 0

    @classmethod
    def create(
        cls,
        *,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID | None,
        action: AuditAction,
        entity_type: str,
        entity_id: uuid.UUID | None,
        correlation_id: str,
        previous_hash: str = "0" * 64,
        payload: Mapping[str, str | int | float | bool | None] | None = None,
        occurred_at: datetime | None = None,
        sequence: int = 1,
    ) -> AuditEvent:
        event = cls(
            event_id=uuid.uuid4(),
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            correlation_id=correlation_id,
            occurred_at=occurred_at or datetime.now(UTC),
            previous_hash=previous_hash,
            payload=dict(payload or {}),
            hash="",
            sequence=sequence,
        )
        return replace(event, hash=event.compute_hash())

    def compute_hash(self) -> str:
        canonical = json.dumps(
            {
                "event_id": str(self.event_id),
                "tenant_id": str(self.tenant_id),
                "actor_user_id": str(self.actor_user_id) if self.actor_user_id else None,
                "action": self.action.value,
                "entity_type": self.entity_type,
                "entity_id": str(self.entity_id) if self.entity_id else None,
                "correlation_id": self.correlation_id,
                "occurred_at": self.occurred_at.isoformat(),
                "previous_hash": self.previous_hash,
                "payload": self.payload,
                "sequence": self.sequence,
            },
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def verify_integrity(self) -> bool:
        return self.compute_hash() == self.hash

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": str(self.event_id),
            "tenant_id": str(self.tenant_id),
            "actor_user_id": str(self.actor_user_id) if self.actor_user_id else None,
            "action": self.action.value,
            "entity_type": self.entity_type,
            "entity_id": str(self.entity_id) if self.entity_id else None,
            "correlation_id": self.correlation_id,
            "occurred_at": self.occurred_at.isoformat(),
            "previous_hash": self.previous_hash,
            "payload": dict(self.payload),
            "hash": self.hash,
            "sequence": self.sequence,
        }
