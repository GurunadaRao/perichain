from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from perichain.domain.identity.models import User, UserRole
from perichain.domain.identity.value_objects import EmailAddress, HashedPassword, PhoneNumber


def build_user(
    *,
    role: UserRole = UserRole.FARMER,
    tenant_id: uuid.UUID | None = None,
    email: str = "user@example.com",
) -> User:
    return User(
        tenant_id=tenant_id or uuid.uuid4(),
        email=EmailAddress(email),
        hashed_password=HashedPassword("$argon2id$v=19$m=65536,t=3,p=2$fakesaltvalue$fakehashvalue1234567890"),
        full_name="Test User",
        phone_number=PhoneNumber("+919876543210"),
        country="IN",
        role=role,
    )


REGISTER_PAYLOAD = {
    "tenant_name": "Bhimavaram Farmers FPO",
    "full_name": "Rama Rao",
    "email": "rama@example.com",
    "password": "StrongPassword!234",
    "phone_number": "+919876543210",
    "country": "IN",
    "role": "FARMER",
}


def register_payload(**overrides: object) -> dict[str, object]:
    return {**REGISTER_PAYLOAD, **overrides}


def future(minutes: int = 5) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)
