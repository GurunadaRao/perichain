from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

STRICT = ConfigDict(extra="forbid", str_strip_whitespace=True)
FROM_DTO = ConfigDict(from_attributes=True)


class RegistrationReviewResponse(BaseModel):
    model_config = FROM_DTO

    application_id: uuid.UUID
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    email: str
    full_name: str
    phone_number: str
    role: str
    step: str
    submission_count: int
    legal_name: str | None
    gstin: str | None
    land_identifier: str | None
    address_line: str | None
    pin_code: str | None
    state: str | None


class RegistrationReviewListResponse(BaseModel):
    model_config = FROM_DTO

    items: list[RegistrationReviewResponse]
    total_count: int
    page: int
    page_size: int


class RejectRequest(BaseModel):
    model_config = STRICT

    reason: str = Field(min_length=3, max_length=500)


class DisputeProofResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    quantity_received_kg: float
    received_grade: str | None
    condition: str
    accepted: bool
    notes: str | None
    photo_urls: list[str]


class DisputeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    buyer_name: str
    seller_name: str
    commodity_name: str
    quantity_kg: float
    raised_by: str
    reason: str
    proof: DisputeProofResponse | None = None


class ResolveDisputeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Literal["FULFILLED", "BREACHED"]
    note: str = Field(min_length=3, max_length=256)


class ResolveDisputeResponse(BaseModel):
    id: uuid.UUID
    state: str


class BusinessStatusResponse(BaseModel):
    tenant_id: uuid.UUID
    status: str


class WorkerStatusResponse(BaseModel):
    heartbeat_age_seconds: float | None = Field(description="None until the worker has run once")
    last_tick: dict[str, int]
    outbox: dict[str, int] = Field(description="Email rows by status: PENDING, SENT, DEAD")


class DeadEmailResponse(BaseModel):
    model_config = FROM_DTO

    id: uuid.UUID
    recipient_tenant_id: uuid.UUID
    business_name: str | None
    subject: str
    attempts: int
    last_error: str | None
    created_at: datetime
