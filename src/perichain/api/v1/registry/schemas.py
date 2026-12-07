from __future__ import annotations

import uuid
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

STRICT = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    legal_name: str
    gstin: str | None
    land_identifier: str | None
    address_line: str
    pin_code: str
    state: str
    country: str
    status: str
    geocode_status: str


class LocationRequest(BaseModel):
    model_config = STRICT

    address_line: str = Field(min_length=3, max_length=500)
    pin_code: str = Field(pattern=r"^[0-9]{6}$")
    state: str = Field(min_length=2, max_length=100)


class ListingRequest(BaseModel):
    model_config = STRICT

    product_category: str = Field(min_length=2, max_length=64)
    available_kg: Decimal = Field(ge=0, le=Decimal("99999999"), max_digits=14, decimal_places=3)


class ListingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_category: str
    available_kg: Decimal
    reserved_kg: Decimal
    unit: str
