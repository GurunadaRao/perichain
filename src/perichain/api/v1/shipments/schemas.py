from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

STRICT = ConfigDict(extra="forbid", str_strip_whitespace=True)
FROM_DTO = ConfigDict(from_attributes=True)


class CreateShipmentRequest(BaseModel):
    model_config = STRICT

    vehicle_number: str = Field(min_length=1, max_length=32)
    driver_name: str = Field(min_length=1, max_length=128)
    driver_phone: str = Field(pattern=r"^\+?[0-9]{8,15}$")
    planned_pickup_at: AwareDatetime


class AssignRequest(BaseModel):
    """Either ``carrier`` (who of the two parties carries) or an outside carrier's id."""

    model_config = STRICT

    carrier: Literal["SELLER", "BUYER"] | None = None
    carrier_profile_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def exactly_one(self) -> AssignRequest:
        if (self.carrier is None) == (self.carrier_profile_id is None):
            raise ValueError("Send either carrier or carrier_profile_id.")
        return self


class CheckpointRequest(BaseModel):
    model_config = STRICT

    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    note: str | None = Field(default=None, max_length=256)


class ProblemRequest(BaseModel):
    model_config = STRICT

    reason: str = Field(min_length=3, max_length=256)


class PhotoRequest(BaseModel):
    model_config = STRICT

    content_type: Literal["image/jpeg", "image/png"]


class ProofRequest(BaseModel):
    model_config = STRICT

    quantity_received_kg: float = Field(ge=0, le=100_000_000, allow_inf_nan=False)
    condition: str = Field(min_length=1, max_length=200)
    accepted: bool
    received_grade: str | None = Field(
        default=None, min_length=1, max_length=32, description="The grade you found, compared with the contract's"
    )
    notes: str | None = Field(default=None, max_length=1000)
    photo_keys: list[str] = Field(default_factory=list, max_length=5)


class ProofResponse(BaseModel):
    model_config = FROM_DTO

    quantity_received_kg: float
    received_grade: str | None
    condition: str
    accepted: bool
    notes: str | None
    photo_urls: list[str]


class ShipmentResponse(BaseModel):
    model_config = FROM_DTO

    id: uuid.UUID
    contract_id: uuid.UUID | None
    my_role: str
    state: str
    carrier_name: str | None
    details: dict[str, str | float]
    vehicle_number: str
    driver_name: str
    driver_phone: str
    planned_pickup_at: datetime
    delivered_at: datetime | None
    proof: ProofResponse | None


class ShipmentPageResponse(BaseModel):
    model_config = FROM_DTO

    items: list[ShipmentResponse]
    total: int
    limit: int
    offset: int


class ShipmentEventResponse(BaseModel):
    model_config = FROM_DTO

    seq: int
    action: str
    by: str
    state: str
    occurred_at: datetime
    latitude: float | None
    longitude: float | None
    note: str | None
    reason: str | None


class ShipmentHistoryResponse(BaseModel):
    model_config = FROM_DTO

    items: list[ShipmentEventResponse]
    chain_valid: bool


class CarrierResponse(BaseModel):
    profile_id: uuid.UUID
    legal_name: str
    distance_km: float | None


class PhotoUploadResponse(BaseModel):
    """POST ``upload_url`` as multipart: every field, then the file as ``file``."""

    model_config = FROM_DTO

    storage_key: str
    upload_url: str
    expires_in_seconds: int
    content_type: str
    fields: dict[str, str]
