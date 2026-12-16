from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

STRICT = ConfigDict(extra="forbid", str_strip_whitespace=True)
FROM_DTO = ConfigDict(from_attributes=True)


class ContactRequest(BaseModel):
    """Step 2: the phone to verify (the one given at registration, or a replacement)."""

    model_config = STRICT

    phone_number: str = Field(max_length=32, pattern=r"^\+?[0-9\s\-().]{7,24}$")


class DesignationRequest(BaseModel):
    """Step 3: business details and typed evidence. Farmers give ``land_identifier``;
    every other role gives ``gstin`` (format-checked only; there is no government lookup)."""

    model_config = STRICT

    legal_name: str = Field(min_length=2, max_length=255)
    gstin: str | None = Field(default=None, max_length=15)
    land_identifier: str | None = Field(default=None, max_length=64)
    address_line: str = Field(min_length=3, max_length=500)
    pin_code: str = Field(pattern=r"^[0-9]{6}$")
    state: str = Field(min_length=2, max_length=100)


class OnboardingStatusResponse(BaseModel):
    model_config = FROM_DTO

    step: str
    email_verified: bool
    phone_verified: bool
    submissions_remaining: int
    rejection_reason: str | None = None
