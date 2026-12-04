from __future__ import annotations

import math
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

STRICT = ConfigDict(extra="forbid", str_strip_whitespace=True)
FROM_DTO = ConfigDict(from_attributes=True)


class MatchDemandRequest(BaseModel):
    model_config = STRICT

    product_category: str = Field(min_length=2, max_length=64)
    quantity_kg: float = Field(gt=0, le=1_000_000_000)
    country: str = Field(pattern=r"^[A-Za-z]{2}$")
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    interest_vector: list[float] = Field(min_length=1, max_length=64)
    max_distance_km: float | None = Field(default=None, gt=0, le=20_000)
    limit: int | None = Field(default=None, ge=1, le=50)

    @field_validator("interest_vector")
    @classmethod
    def _finite_vector(cls, values: list[float]) -> list[float]:
        if any(not math.isfinite(value) for value in values):
            raise ValueError("Vector values must be finite.")
        return values


class CandidateMatchResponse(BaseModel):
    model_config = FROM_DTO

    profile_id: uuid.UUID
    legal_name: str
    country: str
    verification_status: str
    available_kg: float
    distance_km: float
    s_geo: float
    s_nat: float
    s_int: float
    s_total: float
    factors: list[str]


class MatchDemandResponse(BaseModel):
    model_config = FROM_DTO

    tenant_id: uuid.UUID
    product_category: str
    evaluated_count: int
    items: list[CandidateMatchResponse]
