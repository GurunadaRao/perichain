from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from perichain.domain.contracts.aggregate import Party

STRICT = ConfigDict(extra="forbid", str_strip_whitespace=True)
FROM_DTO = ConfigDict(from_attributes=True)


class TermsRequest(BaseModel):
    model_config = STRICT

    commodity_name: str = Field(min_length=1, max_length=120)
    quantity_kg: float = Field(gt=0, le=100_000_000, allow_inf_nan=False)
    quality_grade: str = Field(min_length=1, max_length=32)
    price_per_kg: float = Field(gt=0, le=1_000_000, allow_inf_nan=False)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    temperature_min_c: float = Field(ge=-100, le=100, allow_inf_nan=False)
    temperature_max_c: float = Field(ge=-100, le=100, allow_inf_nan=False)
    pickup_latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    pickup_longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    delivery_latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    delivery_longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    delivery_window_start: datetime
    delivery_window_end: datetime
    penalty_per_hour_delay: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    penalty_per_excursion_hour: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    product_category: str = Field(
        min_length=1, max_length=32, description="A listing category, e.g. STRAWBERRY or GRAIN"
    )


class CreateContractRequest(BaseModel):
    model_config = STRICT

    my_role: Party
    counterparty_profile_id: uuid.UUID = Field(description="profile_id from a search result")
    terms: TermsRequest


class ActionRequest(BaseModel):
    """Optional body for offer, accept, reject and cancel."""

    model_config = STRICT

    listing_id: uuid.UUID | None = Field(default=None, description="A seller's listing to reserve")
    reason: str | None = Field(default=None, max_length=256)


class TermsResponse(TermsRequest):
    model_config = FROM_DTO

    product_category: str | None = None  # type: ignore[assignment]  # older contracts have none


class ContractResponse(BaseModel):
    model_config = FROM_DTO

    id: uuid.UUID
    buyer_tenant_id: uuid.UUID
    seller_tenant_id: uuid.UUID
    buyer_name: str
    seller_name: str
    initiated_by: str
    my_role: str
    state: str
    current_version: int
    terms: TermsResponse
    locked_listing_id: uuid.UUID | None
    locked_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ContractPageResponse(BaseModel):
    model_config = FROM_DTO

    items: list[ContractResponse]
    total: int
    limit: int
    offset: int


class ContractEventResponse(BaseModel):
    model_config = FROM_DTO

    seq: int
    action: str
    party: str
    occurred_at: datetime | None
    version: int | None
    state: str | None


class ContractEventListResponse(BaseModel):
    model_config = FROM_DTO

    items: list[ContractEventResponse]
    chain_valid: bool


class DisputeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=256)
