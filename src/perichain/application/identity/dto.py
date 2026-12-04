from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from perichain.application.common.pagination import PaginatedList
from perichain.application.ports.identity import TokenPair
from perichain.domain.identity.models import UserRole


@dataclass(frozen=True, slots=True)
class RegisterUserCommand:
    tenant_name: str
    full_name: str
    email: str
    password: str = field(repr=False)  # prevents accidental logging of the command
    phone_number: str
    country: str
    role: UserRole


@dataclass(frozen=True, slots=True)
class RegisteredUser:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    full_name: str
    role: str
    status: str
    verification_status: str


@dataclass(frozen=True, slots=True)
class OTPChallengeResult:
    challenge_id: uuid.UUID
    channel: str
    expires_in_seconds: int
    dev_code: str | None = None


@dataclass(frozen=True, slots=True)
class UserProfile:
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


@dataclass(frozen=True, slots=True)
class AuthenticationResult:
    tokens: TokenPair
    user: UserProfile


@dataclass(frozen=True, slots=True)
class TenantSummary:
    tenant_id: uuid.UUID
    name: str
    status: str


@dataclass(frozen=True, slots=True)
class TenantList:
    items: PaginatedList[TenantSummary]
