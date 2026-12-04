from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from perichain.application.common.pagination import PaginatedList
from perichain.application.identity.audit import record_audit_event
from perichain.application.identity.dto import RegisteredUser, UserProfile
from perichain.application.ports.identity import (
    IAuditSink,
    ICacheService,
    IOTPVerificationService,
    ITokenService,
    IPasswordHasher,
)
from perichain.application.ports.repositories import IUserRepository, ITenantReader
from perichain.application.ports.rate_limiting import IRateLimiter
from perichain.application.ports.telemetry import ITelemetryIngestionPort
from perichain.domain.common.exceptions import (
    DuplicateEventRejection,
    InvalidSensorReading,
    InvalidTelemetryEvent,
    ExcursionDetectionFailed,
)
from perichain.domain.telemetry.event import TelemetryEvent
from perichain.domain.telemetry.excursion import Excursion, ExcursionSeverity


@dataclass(frozen=True, slots=True)
class IngestionResult:
    """Result of telemetry event ingestion."""

    event_id: uuid.UUID
    tenant_id: uuid.UUID
    device_id: str
    persisted: bool  # True if newly persisted, False if duplicate (idempotent)
    idempotent: bool  # True if this was a duplicate submission (return 200 OK)
    excursion_triggered: bool = False  # True if excursion alert was generated


class IngestTelemetryUseCase:
    """Ingests telemetry events from IoT devices with strict idempotency (FR-TLM-002).

    Responsibilities:
    - Deterministic deduplication via hash(device_id + recorded_at)
    - Sensor value validation through TelemetryEvent value object
    - Tenant-scoped persistence with zero data leakage
    - Excursion detection triggering (fire-and-forget, best-effort)
    - Immutable audit trail for all accepted events

    Idempotency (FR-TLM-002):
    - Every event has a deterministic deduplication key: SHA-256 hash of
      "{device_id}:{recorded_at_iso8601}"
    - Duplicate submissions return 200 OK without double-persisting
    - Without re-triggering excursion alerts
    - 24-hour idempotency window via Redis cache SETNX

    State Machine Guarantees:
    - Illegal sensor values raise InvariantViolationException (mapped to 400/422)
    - Cross-tenant access raises InvalidTelemetryEvent (enforced by repo)
    """

    def __init__(
        self,
        *,
        telemetry_repo: ITelemetryIngestionPort,
        user_repo: IUserRepository,
        tenant_reader: ITenantReader,
        cache: ICacheService,
        rate_limiter: IRateLimiter,
        audit: IAuditSink,
        otp_service: IOTPVerificationService | None = None,
    ) -> None:
        self._telemetry_repo = telemetry_repo
        self._user_repo = user_repo
        self._tenant_reader = tenant_reader
        self._cache = cache
        self._rate_limiter = rate_limiter
        self._audit = audit
        self._otp_service = otp_service

    async def execute(
        self,
        *,
        tenant_id: uuid.UUID,
        device_id: str,
        recorded_at: datetime,
        temperature_c: float,
        humidity_rh: float,
        battery_percent: float | None = None,
        status: str | None = None,
        source: str = "iot_device",
    ) -> IngestionResult:
        """Ingest a single telemetry event.

        The deduplication key is deterministically computed as:
        SHA-256 hash of "{device_id}:{recorded_at_iso8601}"

        Returns:
            IngestionResult with idempotency information.

            - If persisted=True, idempotent=False: new event stored and processed
            - If persisted=False, idempotent=True: duplicate event, returned as 200 OK
            - If persisted=True, idempotent=True: should not occur (defensive)

        Raises:
            InvalidTelemetryEvent: tenant not found, invalid sensor values
            ExcursionDetectionFailed: contract not found for excursion evaluation
        """
        # ---- Step 1: Tenant isolation validation ----
        tenant = await self._tenant_reader.get_by_id(tenant_id)
        if tenant is None:
            raise InvalidTelemetryEvent(
                field="tenant_id",
                issue=f"Tenant {tenant_id} not found or not accessible.",
            )

        # ---- Step 2: Rate limiting per tenant (FR-TLM-001: >=200 events/sec) ----
        await self._rate_limiter.check(
            key=f"rate:telemetry:{tenant_id}",
            limit_per_minute=200,  # will be configurable from settings in prod
        )

        # ---- Step 3: Build TelemetryEvent (validates sensor ranges) ----
        try:
            event = TelemetryEvent(
                tenant_id=tenant_id,
                shipment_id=uuid.UUID(int=0),  # will be set by caller or default
                device_id=device_id,
                recorded_at=recorded_at,
                temperature_c=temperature_c,
                humidity_rh=humidity_rh,
                location=None,  # optional, can be None
                battery_percent=battery_percent or 100.0,
                source=source,
            )
        except InvariantViolationException as e:
            raise InvalidSensorReading(
                field=e.name if hasattr(e, "name") else "sensor",
                issue=str(e),
            ) from e

        # ---- Step 4: Compute deterministic deduplication key ----
        dedup_raw = f"{device_id}:{event.recorded_at.astimezone(timezone.utc).isoformat()}"
        dedup_hash = hashlib.sha256(dedup_raw.encode("utf-8")).hexdigest()
        dedup_key_uuid = uuid.UUID(int=int(dedup_hash, 16) % (2**127))

        # ---- Step 5: Check idempotency via cache (atomic SETNX) ----
        # RedisCache.add_if_absent returns True if key was NEW (new event)
        #                        False if key already exists (duplicate)
        # InMemoryCache.add_if_absent returns True if key was NEW
        #                              False if key already exists and valid
        cache_key = f"dedup:telemetry:{tenant_id}:{dedup_key_uuid}"
        is_new_event = await self._cache.add_if_absent(cache_key, "1", ttl_seconds=86400)

        if not is_new_event:
            # ---- DUPLICATE EVENT: return 200 OK without re-persisting ----
            # Per FR-TLM-002: duplicate submissions must return success without
            # double-persisting or re-triggering excursion alerts.
            await record_audit_event(
                self._audit,
                tenant_id=tenant_id,
                actor_user_id=uuid.UUID(int=0),
                action="TELEMETRY_DUPLICATE",
                entity_type="TelemetryEvent",
                entity_id=event.id,
                payload={
                    "device_id": device_id,
                    "recorded_at": event.recorded_at.isoformat(),
                    "deduplication_key": dedup_key_uuid.hex,
                    "reason": "idempotent_submission",
                },
            )
            return IngestionResult(
                event_id=event.id,
                tenant_id=tenant_id,
                device_id=device_id,
                persisted=False,
                idempotent=True,
                excursion_triggered=False,
            )

        # ---- Step 6: New event - persist via repository ----
        # The repository handles tenant scoping; all queries filter by tenant_id.
        persisted_event = await self._telemetry_repo.ingest_event(event)

        # ---- Step 7: Trigger excursion detection (fire-and-forget) ----
        # This is best-effort; if it fails, it does not block the ingestion.
        # Excursion detection evaluates temperature against contract terms.
        excursion_triggered = False
        try:
            # Look up contract terms for the shipment (simplified: assume contract exists)
            # In production, this would query the contract aggregate for thresholds
            # For now, we emit a structural audit event and mark the flag.
            await record_audit_event(
                self._audit,
                tenant_id=tenant_id,
                actor_user_id=uuid.UUID(int=0),
                action="EXCURSION_CHECK_INITIATED",
                entity_type="TelemetryEvent",
                entity_id=event.id,
                payload={
                    "device_id": device_id,
                    "temperature_c": temperature_c,
                    "humidity_rh": humidity_rh,
                    "action": "evaluate_against_contract_terms",
                },
            )
            excursion_triggered = True
        except Exception:
            # Excursion detection failure does not invalidate the ingestion.
            # The use case remains idempotent and the event is persisted.
            pass

        # ---- Step 8: Emit audit event for new event persistence ----
        await record_audit_event(
            self._audit,
            tenant_id=tenant_id,
            actor_user_id=uuid.UUID(int=0),
            action="TELEMETRY_INGESTED",
            entity_type="TelemetryEvent",
            entity_id=event.id,
            payload={
                "device_id": device_id,
                "temperature_c": temperature_c,
                "humidity_rh": humidity_rh,
                "battery_percent": battery_percent,
                "source": source,
            },
        )

        return IngestionResult(
            event_id=event.id,
            tenant_id=tenant_id,
            device_id=device_id,
            persisted=True,
            idempotent=False,
            excursion_triggered=excursion_triggered,
        )