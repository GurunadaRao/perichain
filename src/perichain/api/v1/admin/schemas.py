from __future__ import annotations

import uuid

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
