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
    func,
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
        # Phones are stored normalised (E.164), so equal numbers are equal strings.
        UniqueConstraint("phone_number", name="uq_users_phone_number"),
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


class RegistrationApplicationModel(Base, TenantScopedMixin, TimestampMixin):
    __tablename__ = "registration_applications"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_registration_applications_user"),
        CheckConstraint(
            "submission_count BETWEEN 0 AND 3", name="ck_registration_applications_submissions"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", name="fk_registration_applications_tenant_id"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", name="fk_registration_applications_user_id"),
        nullable=False,
    )
    step: Mapped[str] = mapped_column(String(32), nullable=False)
    submission_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rejection_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)


class BusinessProfileModel(Base, TenantScopedMixin, TimestampMixin):
    """Tenant-private business details and evidence (never exposed to other tenants)."""

    __tablename__ = "business_profiles"
    __table_args__ = (UniqueConstraint("tenant_id", name="uq_business_profiles_tenant"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", name="fk_business_profiles_tenant_id"),
        index=True,
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(48), nullable=False)
    legal_name: Mapped[str] = mapped_column(String(255), nullable=False)
    gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)
    land_identifier: Mapped[str | None] = mapped_column(String(64), nullable=True)
    address_line: Mapped[str] = mapped_column(String(500), nullable=False)
    pin_code: Mapped[str] = mapped_column(String(6), nullable=False)
    state: Mapped[str] = mapped_column(String(100), nullable=False)
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    geocode_status: Mapped[str] = mapped_column(String(32), nullable=False)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)


class ListingModel(Base, TenantScopedMixin, TimestampMixin):
    """Tenant-private stock. Never read across tenants; search uses match_candidates."""

    __tablename__ = "listings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "product_category", name="uq_listings_tenant_category"),
        CheckConstraint("available_kg >= 0", name="ck_listings_available_kg"),
        CheckConstraint("reserved_kg >= 0 AND reserved_kg <= available_kg", name="ck_listings_reserved_kg"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", name="fk_listings_tenant_id"),
        index=True,
        nullable=False,
    )
    profile_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("business_profiles.id", name="fk_listings_profile_id"),
        nullable=False,
    )
    product_category: Mapped[str] = mapped_column(String(64), nullable=False)
    available_kg: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    reserved_kg: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(8), nullable=False)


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
        UniqueConstraint(
            "tenant_id", "profile_id", "product_category", name="uq_match_candidates_profile_category"
        ),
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


class ContractModel(Base, TimestampMixin):
    """A contract shared by two tenants. Not tenant-scoped: visibility is by party columns."""

    __tablename__ = "contracts"
    __table_args__ = (
        UniqueConstraint("id", "buyer_tenant_id", "seller_tenant_id", name="uq_contracts_id_parties"),
        CheckConstraint("buyer_tenant_id <> seller_tenant_id", name="ck_contracts_distinct_parties"),
        CheckConstraint(
            "creator_tenant_id IN (buyer_tenant_id, seller_tenant_id)", name="ck_contracts_creator_is_party"
        ),
        CheckConstraint("initiated_by IN ('BUYER', 'SELLER')", name="ck_contracts_initiated_by"),
        Index("ix_contracts_buyer_tenant_id", "buyer_tenant_id"),
        Index("ix_contracts_seller_tenant_id", "seller_tenant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    buyer_tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", name="fk_contracts_buyer_tenant_id"), nullable=False
    )
    seller_tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", name="fk_contracts_seller_tenant_id"), nullable=False
    )
    creator_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    initiated_by: Mapped[str] = mapped_column(String(8), nullable=False)
    disputed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    buyer_name: Mapped[str] = mapped_column(String(255), nullable=False)
    seller_name: Mapped[str] = mapped_column(String(255), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, nullable=False)
    terms: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    locked_listing_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    proposed_by: Mapped[str | None] = mapped_column(String(8))
    pending_terms: Mapped[dict[str, object] | None] = mapped_column(JSON)
    pending_by: Mapped[str | None] = mapped_column(String(8))
    pending_reason: Mapped[str | None] = mapped_column(String(256))


class ContractVersionModel(Base, TimestampMixin):
    """Immutable terms snapshot. Insert-only."""

    __tablename__ = "contract_versions"
    __table_args__ = (UniqueConstraint("contract_id", "version_number", name="uq_contract_versions_number"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    contract_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    buyer_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    seller_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    terms: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    change_reason: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="INITIAL")
    proposed_by: Mapped[str | None] = mapped_column(String(8))


class ReservationModel(Base, TimestampMixin):
    """Stock held for a contract. Only the seller writes it (the buyer may only release)."""

    __tablename__ = "reservations"
    __table_args__ = (
        UniqueConstraint("contract_id", name="uq_reservations_contract"),
        CheckConstraint("quantity_kg > 0", name="ck_reservations_quantity"),
        CheckConstraint("status IN ('ACTIVE', 'RELEASED')", name="ck_reservations_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    contract_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    listing_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("listings.id", name="fk_reservations_listing_id"), nullable=False
    )
    buyer_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    seller_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    quantity_kg: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)


class ContractEventModel(Base):
    """Per-contract hash chain. Insert-only; ``occurred_at`` is the database clock."""

    __tablename__ = "contract_events"
    __table_args__ = (UniqueConstraint("contract_id", "seq", name="uq_contract_events_seq"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    contract_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    buyer_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    seller_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)


class ShipmentModel(Base, TimestampMixin):
    """One delivery per contract, shared by buyer, seller and carrier."""

    __tablename__ = "shipments"
    __table_args__ = (UniqueConstraint("contract_id", name="uq_shipments_contract"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    contract_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    buyer_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    seller_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    carrier_tenant_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    carrier_name: Mapped[str | None] = mapped_column(String(255))
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    resume_state: Mapped[str | None] = mapped_column(String(16))
    problem_by_tenant_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    details: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    vehicle_number: Mapped[str] = mapped_column(String(32), nullable=False)
    driver_name: Mapped[str] = mapped_column(String(128), nullable=False)
    driver_phone: Mapped[str] = mapped_column(String(20), nullable=False)
    planned_pickup_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ShipmentEventModel(Base):
    __tablename__ = "shipment_events"
    __table_args__ = (UniqueConstraint("shipment_id", "seq", name="uq_shipment_events_seq"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    shipment_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DeliveryProofModel(Base):
    __tablename__ = "delivery_proofs"

    shipment_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    quantity_received_kg: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    condition: Mapped[str] = mapped_column(String(256), nullable=False)
    accepted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    notes: Mapped[str | None] = mapped_column(String(1000))
    photo_keys: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    recorded_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    received_grade: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ContractComplianceModel(Base):
    """What a delivery was checked against. One row per contract, written once."""

    __tablename__ = "contract_compliance"

    contract_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    buyer_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    seller_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    basis: Mapped[str] = mapped_column(String(16), nullable=False)
    delay_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    contracted_kg: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    received_kg: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    contracted_grade: Mapped[str] = mapped_column(String(32), nullable=False)
    received_grade: Mapped[str | None] = mapped_column(String(32))
    grade_matches: Mapped[bool | None] = mapped_column(Boolean)
    temperature_status: Mapped[str] = mapped_column(String(16), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    gross: Mapped[Decimal] = mapped_column(Numeric(16, 2), nullable=False)
    penalty: Mapped[Decimal] = mapped_column(Numeric(16, 2), nullable=False)
    amount_due: Mapped[Decimal] = mapped_column(Numeric(16, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ContractSettlementModel(Base):
    """One party's confirmation that the payment happened. Two rows settle the contract."""

    __tablename__ = "contract_settlements"

    contract_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    party: Mapped[str] = mapped_column(String(8), primary_key=True)
    buyer_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    seller_tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    confirmed_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CarrierDirectoryModel(Base):
    __tablename__ = "carrier_directory"

    profile_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, unique=True)
    legal_name: Mapped[str] = mapped_column(String(255), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
