from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Optional

from pydantic import BaseModel, Field, UUID4, validator

from perichain.domain.identity.models import UserRole


STRICT = BaseModel.model_config if hasattr(BaseModel, "model_config") else {"extra": "forbid"}


class TelemetryEventCreate(BaseModel):
    """Schema for a single telemetry event ingestion request."""

    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    device_id: str = Field(
        min_length=1,
        max_length=128,
        description="IoT device identifier (e.g., TRK-42-AB123).",
    )
    recorded_at: str = Field(
        description="ISO 8601 timestamp when the reading was recorded (UTC recommended).",
        pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$",
    )
    temperature_c: float = Field(
        ge=-50.0,
        le=80.0,
        description="Temperature in Celsius. Plausible sensor range: -50°C to +80°C.",
    )
    humidity_rh: float = Field(
        ge=0.0,
        le=100.0,
        description="Relative humidity in percentage. Plausible sensor range: 0% to 100%.",
    )
    battery_percent: Optional[float] = Field(
        default=100.0,
        ge=0.0,
        le=100.0,
        description="Battery level in percentage. 0% to 100%.",
    )
    status: Optional[str] = Field(
        default="NORMAL",
        description="Event status: NORMAL, WARNING, EXCURSION.",
    )
    source: Optional[str] = Field(
        default="iot_device",
        max_length=64,
        description="Source of the reading (e.g., iot_device, gateway, simulator).",
    )

    @validator("recorded_at")
    def validate_utc(cls, v: str) -> str:
        """Ensure the timestamp is timezone-aware or treated as UTC."""
        # FastAPI/Parse will handle the actual datetime parsing;
        # we just validate the format here.
        if "T" not in v:
            raise ValueError("recorded_at must be ISO 8601 format with time component.")
        return v


class TelemetryEventResponse(BaseModel):
    """Schema for a telemetry event response."""

    model_config = {"from_attributes": True}

    event_id: uuid.UUID
    tenant_id: uuid.UUID
    device_id: str
    recorded_at: str
    temperature_c: float
    humidity_rh: float
    battery_percent: float
    status: str
    source: str
    idempotent: bool
    persisted: bool


class IngestionResultResponse(BaseModel):
    """Schema for the ingestion result response."""

    model_config = {"from_attributes": True}

    event_id: uuid.UUID
    tenant_id: uuid.UUID
    device_id: str
    persisted: bool
    idempotent: bool
    excursion_triggered: bool = False


class BatchIngestionResult(BaseModel):
    """Schema for batch ingestion summary."""

    model_config = {"from_attributes": True}

    total_events: int
    persisted_count: int
    idempotent_count: int
    results: list[IngestionResultResponse]


class ErrorDetail(BaseModel):
    field: str
    issue: str


class ErrorBody(BaseModel):
    code: str
    message: str
    correlation_id: str
    timestamp: str
    details: list[ErrorDetail] = []


class ErrorResponse(BaseModel):
    error: ErrorBody