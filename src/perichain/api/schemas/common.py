from __future__ import annotations

from datetime import datetime, timezone

from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    field: str | None = None
    issue: str


class ErrorBody(BaseModel):
    code: str
    message: str
    correlation_id: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    details: list[ErrorDetail] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    """Standardized API error envelope required across all PeriChain endpoints."""

    error: ErrorBody


def build_error_response(
    *,
    code: str,
    message: str,
    correlation_id: str,
    status_code: int,
    details: list[ErrorDetail] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Single builder for middleware- and handler-produced error envelopes."""
    payload = ErrorResponse(
        error=ErrorBody(
            code=code,
            message=message,
            correlation_id=correlation_id,
            details=details or [],
        )
    )
    return JSONResponse(
        status_code=status_code, content=payload.model_dump(mode="json"), headers=headers
    )

