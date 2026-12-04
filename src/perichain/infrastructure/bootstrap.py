from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from perichain.application.identity.policy import IdentityPolicy
from perichain.application.matching.policy import MatchingPolicy
from perichain.application.ports.matching import ICounterpartySearchPort
from perichain.application.ports.identity import (
    IAuditSink,
    ICacheService,
    IOTPChallengeStore,
    IOTPVerificationService,
    IPasswordHasher,
    ITokenService,
)
from perichain.application.ports.rate_limiting import IRateLimiter
from perichain.application.ports.repositories import ITenantRepository, IUserRepository
from perichain.infrastructure.cache.cache import InMemoryCache, RedisCache
from perichain.infrastructure.cache.rate_limiter import InMemoryRateLimiter, RedisRateLimiter
from perichain.infrastructure.config import Settings, settings as global_settings
from perichain.infrastructure.geo.candidates import (
    InMemoryCounterpartySearch,
    SQLAlchemyCounterpartySearch,
)
from perichain.infrastructure.persistence.audit_sinks import InMemoryAuditSink, SQLAlchemyAuditSink
from perichain.infrastructure.persistence.in_memory_repositories import (
    InMemoryTenantRepository,
    InMemoryUserRepository,
)
from perichain.infrastructure.persistence.otp_challenge_store import (
    InMemoryOTPChallengeStore,
    RedisOTPChallengeStore,
)
from perichain.infrastructure.persistence.sqlalchemy_repositories import (
    SQLAlchemyTenantRepository,
    SQLAlchemyUserRepository,
)
from perichain.infrastructure.security.otp_service import (
    MockOTPVerificationService,
    TwilioConfig,
    TwilioOTPVerificationService,
)
from perichain.infrastructure.security.password_hasher import Argon2idPasswordHasher
from perichain.infrastructure.security.token_service import JwtTokenService, TokenServiceConfig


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
    audit_factory: Callable[[AsyncSession], IAuditSink]
    counterparty_search_factory: Callable[[AsyncSession], ICounterpartySearchPort]
    matching_policy: MatchingPolicy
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
        ),
        cache=cache,
    )


def build_default_services(settings: Settings | None = None) -> AppServices:
    """Production/development wiring backed by PostgreSQL, Redis and Twilio."""
    cfg = settings or global_settings
    # No hardcoded credential: dev gets an ephemeral secret, prod must supply one.
    secret = cfg.SECRET_KEY or secrets.token_urlsafe(48)
    cache = RedisCache(cfg.REDIS_URL)
    rate_limiter = RedisRateLimiter(cfg.REDIS_URL)
    otp_service: IOTPVerificationService
    if cfg.is_production:
        otp_service = TwilioOTPVerificationService(
            secret=secret,
            code_length=cfg.OTP_CODE_LENGTH,
            config=TwilioConfig(
                account_sid=cfg.TWILIO_ACCOUNT_SID,
                auth_token=cfg.TWILIO_AUTH_TOKEN,
                from_number=cfg.TWILIO_FROM_NUMBER,
            ),
        )
    else:
        otp_service = MockOTPVerificationService(secret=secret, code_length=cfg.OTP_CODE_LENGTH)

    return AppServices(
        settings=cfg,
        policy=_policy_from(cfg),
        password_hasher=Argon2idPasswordHasher(),
        token_service=_build_token_service(secret, cfg, cache),
        otp_service=otp_service,
        cache=cache,
        rate_limiter=rate_limiter,
        challenge_store=RedisOTPChallengeStore(cache),
        user_repository_factory=SQLAlchemyUserRepository,
        tenant_repository_factory=SQLAlchemyTenantRepository,
        audit_factory=SQLAlchemyAuditSink,
        counterparty_search_factory=SQLAlchemyCounterpartySearch,
        matching_policy=MatchingPolicy(),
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
    audit = InMemoryAuditSink()
    candidates = InMemoryCounterpartySearch()
    otp_service: IOTPVerificationService = MockOTPVerificationService(
        secret=secret, code_length=cfg.OTP_CODE_LENGTH
    )

    return AppServices(
        settings=cfg,
        policy=_policy_from(cfg),
        password_hasher=Argon2idPasswordHasher(),
        token_service=_build_token_service(secret, cfg, cache),
        otp_service=otp_service,
        cache=cache,
        rate_limiter=rate_limiter,
        challenge_store=InMemoryOTPChallengeStore(),
        user_repository_factory=lambda _session: users,
        tenant_repository_factory=lambda _session: tenants,
        audit_factory=lambda _session: audit,
        counterparty_search_factory=lambda _session: candidates,
        matching_policy=MatchingPolicy(),
        uses_database=False,
    )
