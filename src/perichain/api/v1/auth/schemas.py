from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from perichain.domain.identity.models import UserRole
from perichain.domain.identity.otp import OTPChannel

STRICT = ConfigDict(extra="forbid", str_strip_whitespace=True)
# Response models are validated from frozen application DTOs, not plain dicts.
FROM_DTO = ConfigDict(from_attributes=True)


class RegisterRequest(BaseModel):
    model_config = STRICT

    tenant_name: str = Field(min_length=2, max_length=255)
    full_name: str = Field(min_length=2, max_length=255)
    email: str = Field(max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
    password: SecretStr = Field(min_length=12, max_length=128)
    phone_number: str = Field(max_length=32, pattern=r"^\+?[0-9\s\-()]{7,20}$")
    country: str = Field(pattern=r"^[A-Za-z]{2}$")
    role: UserRole


class LoginRequest(BaseModel):
    model_config = STRICT

    email: str = Field(max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
    password: SecretStr = Field(min_length=1, max_length=128)


class ForgotPasswordRequest(BaseModel):
    model_config = STRICT

    email: str = Field(max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")


class ForgotPasswordResponse(BaseModel):
    message: str = "If that account exists, a reset code has been emailed."
    dev_code: str | None = None  # local/test only


class ResetPasswordRequest(ForgotPasswordRequest):
    code: str = Field(min_length=4, max_length=8, pattern=r"^[0-9]+$")
    new_password: SecretStr = Field(min_length=12, max_length=128)


class RefreshRequest(BaseModel):
    model_config = STRICT

    refresh_token: str = Field(min_length=20, max_length=256)


class LogoutRequest(BaseModel):
    model_config = STRICT

    refresh_token: str | None = Field(default=None, max_length=256)


class OTPRequest(BaseModel):
    model_config = STRICT

    channel: OTPChannel


class OTPVerifyRequest(BaseModel):
    model_config = STRICT

    challenge_id: uuid.UUID
    code: str = Field(min_length=4, max_length=8, pattern=r"^[0-9]+$")


class RegisteredUserResponse(BaseModel):
    model_config = FROM_DTO

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    full_name: str
    role: str
    status: str
    verification_status: str


class TokenResponse(BaseModel):
    model_config = FROM_DTO

    access_token: str
    refresh_token: str
    token_type: str
    expires_in: int
    user: UserProfileResponse


class UserProfileResponse(BaseModel):
    model_config = FROM_DTO

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    full_name: str
    role: str
    status: str
    verification_status: str
    phone_number: str
    country: str
    can_transact: bool


class OTPResponse(BaseModel):
    model_config = FROM_DTO

    challenge_id: uuid.UUID
    channel: str
    expires_in_seconds: int
    dev_code: str | None = None


class TenantSummaryResponse(BaseModel):
    model_config = FROM_DTO

    tenant_id: uuid.UUID
    name: str
    status: str


class TenantListResponse(BaseModel):
    model_config = FROM_DTO

    items: list[TenantSummaryResponse]
    total_count: int
    page: int
    page_size: int
    total_pages: int


class UserListResponse(BaseModel):
    model_config = FROM_DTO

    items: list[UserProfileResponse]
    total_count: int
    page: int
    page_size: int
    total_pages: int


TokenResponse.model_rebuild()
