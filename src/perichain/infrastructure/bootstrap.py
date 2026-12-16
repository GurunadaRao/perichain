from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.identity.policy import IdentityPolicy
from perichain.application.matching.policy import MatchingPolicy
from perichain.application.ports.completion import IComplianceRepository, ISettlementRepository
from perichain.application.ports.geocoding import IGeocoder
from perichain.application.ports.identity import (
    IAuditSink,
    ICacheService,
    IOTPChallengeStore,
    IOTPVerificationService,
    IPasswordHasher,
    ISecurityEvents,
    ITokenService,
)
from perichain.application.ports.inventory import IInventoryLockPort
from perichain.application.ports.matching import ICounterpartySearchPort
from perichain.application.ports.notifications import INotificationRepository
from perichain.application.ports.rate_limiting import IRateLimiter
from perichain.application.ports.repositories import (
    IBusinessProfileRepository,
    ICandidateProjection,
    IContractEventLog,
    IContractRepository,
    IListingRepository,
    IPublicDirectory,
    IRegistrationApplicationRepository,
    ITenantRepository,
    IUserRepository,
)
from perichain.application.ports.shipments import ICarrierDirectory, IShipmentRepository
from perichain.application.ports.storage import IObjectStore
from perichain.infrastructure.cache.cache import InMemoryCache, RedisCache
from perichain.infrastructure.cache.rate_limiter import InMemoryRateLimiter, RedisRateLimiter
from perichain.infrastructure.config import Settings
from perichain.infrastructure.config import settings as global_settings
from perichain.infrastructure.geo.candidates import (
    InMemoryCounterpartySearch,
    SQLAlchemyCandidateProjection,
    SQLAlchemyCounterpartySearch,
    SQLAlchemyPublicDirectory,
)
from perichain.infrastructure.geo.pin_centroids import PinCentroidGeocoder
from perichain.infrastructure.observability.security_events import (
    RecordingSecurityEvents,
    StructlogSecurityEvents,
)
from perichain.infrastructure.persistence.audit_sinks import InMemoryAuditSink, SQLAlchemyAuditSink
from perichain.infrastructure.persistence.in_memory_repositories import (
    InMemoryBusinessProfileRepository,
    InMemoryListingRepository,
    InMemoryRegistrationApplicationRepository,
    InMemoryTenantRepository,
    InMemoryUserRepository,
)
from perichain.infrastructure.persistence.otp_challenge_store import (
    InMemoryOTPChallengeStore,
    RedisOTPChallengeStore,
)
from perichain.infrastructure.persistence.sqlalchemy_completion import (
    SQLAlchemyComplianceRepository,
    SQLAlchemySettlementRepository,
)
from perichain.infrastructure.persistence.sqlalchemy_contract_events import (
    SQLAlchemyContractEventLog,
)
from perichain.infrastructure.persistence.sqlalchemy_contracts import SQLAlchemyContractRepository
from perichain.infrastructure.persistence.sqlalchemy_inventory import SQLAlchemyInventoryLock
from perichain.infrastructure.persistence.sqlalchemy_notifications import (
    SQLAlchemyNotificationRepository,
)
from perichain.infrastructure.persistence.sqlalchemy_repositories import (
    SQLAlchemyBusinessProfileRepository,
    SQLAlchemyListingRepository,
    SQLAlchemyRegistrationApplicationRepository,
    SQLAlchemyTenantRepository,
    SQLAlchemyUserRepository,
)
from perichain.infrastructure.persistence.sqlalchemy_shipments import (
    InMemoryCarrierDirectory,
    SQLAlchemyCarrierDirectory,
    SQLAlchemyShipmentRepository,
)
from perichain.infrastructure.security.otp_service import (
    DeliveryConfig,
    MockOTPVerificationService,
    Msg91AppsScriptOTPService,
)
from perichain.infrastructure.security.password_hasher import Argon2idPasswordHasher
from perichain.infrastructure.security.token_service import JwtTokenService, TokenServiceConfig
from perichain.infrastructure.storage.minio_store import InMemoryObjectStore, MinioObjectStore


@dataclass(frozen=True, slots=True)
class AppServices:
    """Composition root: all adapters, wired once and injected into the API layer."""

    settings: Settings
    policy: IdentityPolicy
    password_hasher: IPasswordHasher
    token_service: ITokenService
    otp_service: IOTPVerificationService
    cache: ICacheService
    rate_limiter: IRateLimiter
    challenge_store: IOTPChallengeStore
    user_repository_factory: Callable[[AsyncSession], IUserRepository]
    tenant_repository_factory: Callable[[AsyncSession], ITenantRepository]
    registration_repository_factory: Callable[[AsyncSession], IRegistrationApplicationRepository]
    profile_repository_factory: Callable[[AsyncSession], IBusinessProfileRepository]
    audit_factory: Callable[[AsyncSession], IAuditSink]
    counterparty_search_factory: Callable[[AsyncSession], ICounterpartySearchPort]
    listing_repository_factory: Callable[[AsyncSession], IListingRepository]
    candidate_projection_factory: Callable[[AsyncSession], ICandidateProjection]
    # Contracts have one implementation (PostgreSQL, where RLS decides who sees what); the
    # in-memory wiring points at the same classes and is not used to run contract flows.
    contract_repository_factory: Callable[[AsyncSession], IContractRepository]
    contract_event_factory: Callable[[AsyncSession], IContractEventLog]
    inventory_factory: Callable[[AsyncSession], IInventoryLockPort]
    directory_factory: Callable[[AsyncSession], IPublicDirectory]
    shipment_repository_factory: Callable[[AsyncSession], IShipmentRepository]
    compliance_repository_factory: Callable[[AsyncSession], IComplianceRepository]
    settlement_repository_factory: Callable[[AsyncSession], ISettlementRepository]
    notification_repository_factory: Callable[[AsyncSession], INotificationRepository]
    carrier_directory_factory: Callable[[AsyncSession], ICarrierDirectory]
    object_store: IObjectStore
    geocoder: IGeocoder
    matching_policy: MatchingPolicy
    security_events: ISecurityEvents
    # In-memory adapters must not open a database connection on request startup.
    uses_database: bool

    async def close(self) -> None:
        """Releases cache/rate-limiter connections. Safe for in-memory adapters."""
        for resource in (self.cache, self.rate_limiter):
            closer = getattr(resource, "close", None)
            if closer is not None:
                await closer()


def _policy_from(settings: Settings) -> IdentityPolicy:
    return IdentityPolicy(
        otp_code_length=settings.OTP_CODE_LENGTH,
        otp_ttl_seconds=settings.OTP_TTL_SECONDS,
        otp_max_attempts=settings.OTP_MAX_ATTEMPTS,
        otp_resend_cooldown_seconds=settings.OTP_RESEND_COOLDOWN_SECONDS,
        otp_max_resends_per_window=settings.OTP_MAX_RESENDS_PER_WINDOW,
        otp_resend_window_seconds=settings.OTP_RESEND_WINDOW_SECONDS,
        login_max_attempts=settings.LOGIN_MAX_ATTEMPTS,
        login_lock_minutes=settings.LOGIN_LOCK_MINUTES,
    )


def _build_token_service(secret: str, settings: Settings, cache: ICacheService) -> JwtTokenService:
    return JwtTokenService(
        config=TokenServiceConfig(
            secret=secret,
            algorithm=settings.JWT_ALGORITHM,
            issuer=settings.JWT_ISSUER,
            audience=settings.JWT_AUDIENCE,
            access_token_expire_minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES,
            refresh_token_expire_days=settings.REFRESH_TOKEN_EXPIRE_DAYS,
            previous_secrets=(settings.SECRET_KEY_PREVIOUS,) if settings.SECRET_KEY_PREVIOUS else (),
        ),
        cache=cache,
    )


def build_default_services(settings: Settings | None = None) -> AppServices:
    """Production/development wiring backed by PostgreSQL, Redis, MSG91 and Apps Script email."""
    cfg = settings or global_settings
    # No hardcoded credential: dev gets an ephemeral secret, prod must supply one.
    secret = cfg.SECRET_KEY or secrets.token_urlsafe(48)
    cache = RedisCache(cfg.REDIS_URL)
    rate_limiter = RedisRateLimiter(cfg.REDIS_URL)
    otp_service: IOTPVerificationService
    otp_key = cfg.OTP_HMAC_KEY or secret  # dedicated key is mandatory when hardened
    if cfg.is_hardened:  # staging is validated and wired like production
        otp_service = Msg91AppsScriptOTPService(
            secret=otp_key,
            code_length=cfg.OTP_CODE_LENGTH,
            ttl_seconds=cfg.OTP_TTL_SECONDS,
            config=DeliveryConfig(
                msg91_auth_key=cfg.MSG91_AUTH_KEY,
                msg91_template_id=cfg.MSG91_OTP_TEMPLATE_ID,
                email_script_url=cfg.EMAIL_SCRIPT_URL,
                email_script_secret=cfg.EMAIL_SCRIPT_SECRET,
            ),
        )
    else:
        otp_service = MockOTPVerificationService(secret=otp_key, code_length=cfg.OTP_CODE_LENGTH)

    return AppServices(
        settings=cfg,
        policy=_policy_from(cfg),
        password_hasher=Argon2idPasswordHasher(max_concurrency=cfg.ARGON2_MAX_CONCURRENCY),
        token_service=_build_token_service(secret, cfg, cache),
        otp_service=otp_service,
        cache=cache,
        rate_limiter=rate_limiter,
        challenge_store=RedisOTPChallengeStore(cache),
        user_repository_factory=SQLAlchemyUserRepository,
        tenant_repository_factory=SQLAlchemyTenantRepository,
        registration_repository_factory=SQLAlchemyRegistrationApplicationRepository,
        profile_repository_factory=SQLAlchemyBusinessProfileRepository,
        audit_factory=SQLAlchemyAuditSink,
        counterparty_search_factory=SQLAlchemyCounterpartySearch,
        listing_repository_factory=SQLAlchemyListingRepository,
        candidate_projection_factory=SQLAlchemyCandidateProjection,
        contract_repository_factory=SQLAlchemyContractRepository,
        contract_event_factory=SQLAlchemyContractEventLog,
        inventory_factory=SQLAlchemyInventoryLock,
        directory_factory=SQLAlchemyPublicDirectory,
        geocoder=PinCentroidGeocoder(),
        matching_policy=MatchingPolicy(),
        security_events=StructlogSecurityEvents(),
        shipment_repository_factory=SQLAlchemyShipmentRepository,
        compliance_repository_factory=SQLAlchemyComplianceRepository,
        settlement_repository_factory=SQLAlchemySettlementRepository,
        notification_repository_factory=SQLAlchemyNotificationRepository,
        carrier_directory_factory=SQLAlchemyCarrierDirectory,
        object_store=MinioObjectStore(
            endpoint=cfg.MINIO_ENDPOINT,
            access_key=cfg.MINIO_ACCESS_KEY,
            secret_key=cfg.MINIO_SECRET_KEY,
            bucket=cfg.MINIO_BUCKET_NAME,
            secure=cfg.MINIO_SECURE,
        ),
        uses_database=True,
    )


def build_in_memory_services(
    *,
    settings: Settings | None = None,
    secret: str = "test-only-secret-key-with-at-least-32-characters",
) -> AppServices:
    """Dependency-free wiring for unit and acceptance tests (LSP-compatible)."""
    cfg = settings or global_settings
    cache = InMemoryCache()
    rate_limiter = InMemoryRateLimiter()
    users = InMemoryUserRepository()
    tenants = InMemoryTenantRepository()
    applications = InMemoryRegistrationApplicationRepository()
    profiles = InMemoryBusinessProfileRepository()
    audit = InMemoryAuditSink()
    candidates = InMemoryCounterpartySearch()
    listings = InMemoryListingRepository()
    carriers = InMemoryCarrierDirectory()
    otp_service: IOTPVerificationService = MockOTPVerificationService(
        secret=secret, code_length=cfg.OTP_CODE_LENGTH
    )

    return AppServices(
        settings=cfg,
        policy=_policy_from(cfg),
        password_hasher=Argon2idPasswordHasher(max_concurrency=cfg.ARGON2_MAX_CONCURRENCY),
        token_service=_build_token_service(secret, cfg, cache),
        otp_service=otp_service,
        cache=cache,
        rate_limiter=rate_limiter,
        challenge_store=InMemoryOTPChallengeStore(),
        user_repository_factory=lambda _session: users,
        tenant_repository_factory=lambda _session: tenants,
        registration_repository_factory=lambda _session: applications,
        profile_repository_factory=lambda _session: profiles,
        audit_factory=lambda _session: audit,
        counterparty_search_factory=lambda _session: candidates,
        listing_repository_factory=lambda _session: listings,
        candidate_projection_factory=lambda _session: candidates,
        contract_repository_factory=SQLAlchemyContractRepository,
        contract_event_factory=SQLAlchemyContractEventLog,
        inventory_factory=SQLAlchemyInventoryLock,
        directory_factory=SQLAlchemyPublicDirectory,
        geocoder=PinCentroidGeocoder(),
        matching_policy=MatchingPolicy(),
        security_events=RecordingSecurityEvents(),
        shipment_repository_factory=SQLAlchemyShipmentRepository,
        compliance_repository_factory=SQLAlchemyComplianceRepository,
        settlement_repository_factory=SQLAlchemySettlementRepository,
        notification_repository_factory=SQLAlchemyNotificationRepository,
        carrier_directory_factory=lambda _session: carriers,
        object_store=InMemoryObjectStore(),
        uses_database=False,
    )
