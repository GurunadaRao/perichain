from __future__ import annotations

import uuid
import hashlib
from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, Query, status
from fastapi.responses import JSONResponse

from perichain.application.identity.audit import record_audit_event
from perichain.application.identity.dto import UserProfile
from perichain.application.ports.identity import IAuditSink
from perichain.application.ports.repositories import IUserRepository, ITenantReader
from perichain.application.ports.rate_limiting import IRateLimiter
from perichain.application.telemetry.ingest import (
    IngestTelemetryUseCase,
    IngestionResult,
)
from perichain.application.telemetry.excursions import ProcessExcursionsUseCase, ExcursionResult
from perichain.domain.common.exceptions import (
    DuplicateEventRejection,
    InvalidSensorReading,
    InvalidTelemetryEvent,
)
from perichain.api.v1.telemetry.schemas import (
    TelemetryEventCreate,
    IngestionResultResponse,
    BatchIngestionResult,
)

router = APIRouter(prefix="/telemetry", tags=["Telemetry"])