from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from perichain.infrastructure.database.base import Base, TenantScopedMixin, TimestampMixin


class TenantModel(Base, TimestampMixin):
    __tablename__ = "tenants"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    settings: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, nullable=False)


class UserModel(Base, TenantScopedMixin, TimestampMixin):
    __tablename__ = "users"
    __table_args__ = (
        # Global uniqueness preserves the current global-email login contract.
        UniqueConstraint("email", name="uq_users_email_global"),
        Index("ix_users_tenant_status", "tenant_id", "status"),
        Index("ix_users_tenant_email", "tenant_id", "email"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", name="fk_users_tenant_id"),
        index=True,
        nullable=False,
    )
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    phone_number: Mapped[str] = mapped_column(String(32), nullable=False)
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    role: Mapped[str] = mapped_column(String(48), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False)
    is_email_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_phone_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    failed_login_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MatchCandidateModel(Base, TenantScopedMixin, TimestampMixin):
    """Public counterparty read model used only by the matching context.

    It contains no contact details or private identifiers. Only VERIFIED /
    KYC_VERIFIED rows are visible to authenticated tenant users under RLS.
    """

    __tablename__ = "match_candidates"
    __table_args__ = (
        CheckConstraint("latitude BETWEEN -90 AND 90", name="ck_match_candidates_latitude"),
        CheckConstraint("longitude BETWEEN -180 AND 180", name="ck_match_candidates_longitude"),
        CheckConstraint("available_kg >= 0", name="ck_match_candidates_available_kg"),
        CheckConstraint("char_length(country) = 2", name="ck_match_candidates_country"),
        Index(
            "ix_match_candidates_tenant_category",
            "tenant_id",
            "product_category",
            "verification_status",
        ),
        Index(
            "ix_match_candidates_public_search",
            "verification_status",
            "product_category",
            "latitude",
            "longitude",
        ),
        UniqueConstraint("tenant_id", "profile_id", name="uq_match_candidates_profile"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", name="fk_match_candidates_tenant_id"),
        nullable=False,
    )
    profile_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    legal_name: Mapped[str] = mapped_column(String(255), nullable=False)
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    capability_vector: Mapped[list[float]] = mapped_column(JSON, nullable=False)
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False)
    product_category: Mapped[str] = mapped_column(String(64), nullable=False)
    available_kg: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="ACTIVE", nullable=False)


class AuditSequenceModel(Base):
    """Per-tenant lock row that serializes audit hash-chain appends."""

    __tablename__ = "audit_sequences"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", name="fk_audit_sequences_tenant_id"),
        primary_key=True,
    )
    last_sequence: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    last_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class AuditEventModel(Base, TimestampMixin):
    __tablename__ = "audit_events"

    event_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", name="fk_audit_events_tenant_id"),
        index=True,
        nullable=False,
    )
    sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    previous_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSON, default=dict, nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)

    __table_args__ = (
        Index("ix_audit_tenant_occurred", "tenant_id", "occurred_at"),
        Index("uq_audit_tenant_sequence", "tenant_id", "sequence", unique=True),
    )
