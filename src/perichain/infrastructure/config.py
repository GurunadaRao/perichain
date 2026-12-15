from __future__ import annotations

import ipaddress
from functools import lru_cache

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ENVIRONMENTS = ("local", "test", "staging", "production")
HARDENED_ENVIRONMENTS = frozenset({"staging", "production"})
ALLOWED_JWT_ALGORITHMS = frozenset({"HS256"})


def _csv(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


class Settings(BaseSettings):
    """Environment-driven application settings.

    Security rule: no usable secret is hardcoded. In non-production environments an
    ephemeral secret is generated at startup, so development works out of the box
    without shipping a credential in source control. Production requires explicit
    values for every credential via environment variables.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        # Boot errors must never echo configuration values (they include secrets).
        hide_input_in_errors=True,
    )

    # Application
    APP_NAME: str = "PeriChain"
    # No default on purpose: a deploy that forgets APP_ENV must fail to boot, not run
    # in an insecure mode. Copy .env.example for local development (APP_ENV=local).
    APP_ENV: str
    APP_DEBUG: bool = False
    LOG_LEVEL: str = "INFO"
    API_V1_PREFIX: str = "/api/v1"

    # Security (empty in dev -> ephemeral; mandatory in production)
    SECRET_KEY: str = Field(default="", repr=False)
    JWT_ALGORITHM: str = "HS256"
    JWT_ISSUER: str = "perichain"
    JWT_AUDIENCE: str = "perichain-api"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Identity / OTP policy
    OTP_CODE_LENGTH: int = 6
    OTP_TTL_SECONDS: int = 300
    OTP_MAX_ATTEMPTS: int = 5
    OTP_RESEND_COOLDOWN_SECONDS: int = 60
    OTP_MAX_RESENDS_PER_WINDOW: int = 5
    OTP_RESEND_WINDOW_SECONDS: int = 3600
    LOGIN_MAX_ATTEMPTS: int = 5
    LOGIN_LOCK_MINUTES: int = 15

    # HTTP edge controls
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_REQUESTS: int = 100
    RATE_LIMIT_WINDOW_SECONDS: int = 60
    RATE_LIMIT_AUTH_REQUESTS: int = 10
    RATE_LIMIT_AUTH_WINDOW_SECONDS: int = 60
    READINESS_TIMEOUT_SECONDS: float = 1.0
    # Comma-separated lists. Hardened environments (staging/production) must set
    # ALLOWED_HOSTS explicitly and may never use "*" for hosts or CORS origins.
    ALLOWED_HOSTS: str = "*"
    CORS_ALLOWED_ORIGINS: str = ""
    # Only these proxies may supply X-Forwarded-For (CIDRs, comma-separated).
    TRUSTED_PROXY_CIDRS: str = ""
    MAX_REQUEST_BODY_BYTES: int = 1_048_576
    MAX_AUTH_BODY_BYTES: int = 65_536
    REQUEST_TIMEOUT_SECONDS: float = 30.0
    # Scrape token for /metrics (Authorization: Bearer). Required when hardened.
    METRICS_TOKEN: str = Field(default="", repr=False)
    # Dedicated OTP digest key; must differ from SECRET_KEY when hardened.
    OTP_HMAC_KEY: str = Field(default="", repr=False)
    # Rotation: set to the OLD signing secret while its tokens drain (ADR-0005), then unset.
    SECRET_KEY_PREVIOUS: str = Field(default="", repr=False)
    # Max concurrent Argon2 operations (each uses ~64 MiB). Size from load tests (M12).
    ARGON2_MAX_CONCURRENCY: int = 4

    # Database. Runtime credentials must belong to a non-superuser role so RLS
    # cannot be bypassed; the admin URL is reserved for migrations/test setup.
    DATABASE_URL: str = (
        "postgresql+asyncpg://perichain_app:perichain_app_secret@localhost:55432/perichain_db"
    )
    DATABASE_SYNC_URL: str = (
        "postgresql://perichain_app:perichain_app_secret@localhost:55432/perichain_db"
    )
    DATABASE_ADMIN_URL: str = (
        "postgresql+asyncpg://perichain:perichain_secret@localhost:55432/perichain_db"
    )

    # Redis
    REDIS_URL: str = "redis://localhost:6382/0"

    # OTP delivery (production)
    MSG91_AUTH_KEY: str = Field(default="", repr=False)
    MSG91_OTP_TEMPLATE_ID: str = ""  # DLT-approved template containing ##OTP##
    EMAIL_SCRIPT_URL: str = ""  # Apps Script web app /exec URL (scripts/apps_script_email.gs)
    EMAIL_SCRIPT_SECRET: str = Field(default="", repr=False)

    # Object storage
    MINIO_ENDPOINT: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = ""
    MINIO_SECRET_KEY: str = Field(default="", repr=False)
    MINIO_BUCKET_NAME: str = "perichain-evidence"
    MINIO_SECURE: bool = False

    # Shipments: how long a buyer has to accept or reject after the carrier says delivered.
    INSPECTION_WINDOW_HOURS: int = Field(default=24, ge=1)

    # Worker (python -m perichain.cli run-worker). The daily limit leaves room under the Apps
    # Script quota (100 a day on gmail.com) for verification codes, which share it.
    WORKER_INTERVAL_SECONDS: int = Field(default=60, ge=1)
    EMAIL_DAILY_LIMIT: int = Field(default=80, ge=0)

    # Telemetry
    TELEMETRY_DEDUP_TTL_SECONDS: int = 86400
    EXCURSION_DURATION_THRESHOLD_MINUTES: int = 20

    @field_validator("APP_ENV", mode="before")
    @classmethod
    def _known_environment(cls, value: object) -> str:
        env = str(value).strip().lower()
        env = "local" if env == "development" else env  # legacy alias
        if env not in ENVIRONMENTS:
            raise ValueError(f"APP_ENV must be one of {', '.join(ENVIRONMENTS)}.")
        return env

    @field_validator("JWT_ALGORITHM")
    @classmethod
    def _algorithm_allowlist(cls, value: str) -> str:
        if value not in ALLOWED_JWT_ALGORITHMS:  # ADR-0005: HS256 only
            raise ValueError(f"JWT_ALGORITHM must be one of {sorted(ALLOWED_JWT_ALGORITHMS)}.")
        return value

    @field_validator("ARGON2_MAX_CONCURRENCY")
    @classmethod
    def _at_least_one_hash_slot(cls, value: int) -> int:
        if value < 1:
            raise ValueError("ARGON2_MAX_CONCURRENCY must be at least 1.")
        return value

    @field_validator("MAX_REQUEST_BODY_BYTES", "MAX_AUTH_BODY_BYTES", "REQUEST_TIMEOUT_SECONDS")
    @classmethod
    def _positive_edge_limits(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("Edge limits must be positive.")
        return value

    @field_validator("ACCESS_TOKEN_EXPIRE_MINUTES")
    @classmethod
    def _access_token_must_be_short_lived(cls, value: int) -> int:
        if not 1 <= value <= 15:
            raise ValueError("Access tokens must expire within 15 minutes or less.")
        return value

    @field_validator("OTP_CODE_LENGTH")
    @classmethod
    def _deliverable_code_length(cls, value: int) -> int:
        if not 4 <= value <= 8:  # MSG91 minimum is 4, the verify endpoint accepts up to 8
            raise ValueError("OTP_CODE_LENGTH must be between 4 and 8.")
        return value

    @field_validator("OTP_MAX_ATTEMPTS", "LOGIN_MAX_ATTEMPTS")
    @classmethod
    def _positive_policy_values(cls, value: int) -> int:
        if value < 1:
            raise ValueError("Security policy values must be positive.")
        return value

    @field_validator(
        "RATE_LIMIT_REQUESTS",
        "RATE_LIMIT_WINDOW_SECONDS",
        "RATE_LIMIT_AUTH_REQUESTS",
        "RATE_LIMIT_AUTH_WINDOW_SECONDS",
    )
    @classmethod
    def _positive_rate_limit_values(cls, value: int) -> int:
        if value < 1:
            raise ValueError("Rate-limit values must be positive.")
        return value

    @field_validator("READINESS_TIMEOUT_SECONDS")
    @classmethod
    def _positive_readiness_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("Readiness timeout must be positive.")
        return value

    @model_validator(mode="after")
    def _enforce_production_secrets(self) -> Settings:
        if not self.is_hardened:
            return self
        # Debug code exposure and verbose errors are never permitted when hardened.
        self.APP_DEBUG = False
        missing: list[str] = []
        if not self.SECRET_KEY or len(self.SECRET_KEY) < 32:
            missing.append("SECRET_KEY (>=32 chars)")
        if len(self.OTP_HMAC_KEY) < 32 or self.OTP_HMAC_KEY == self.SECRET_KEY:
            missing.append("OTP_HMAC_KEY (>=32 chars, different from SECRET_KEY)")
        previous = self.SECRET_KEY_PREVIOUS
        if previous and (len(previous) < 32 or previous == self.SECRET_KEY):
            missing.append("SECRET_KEY_PREVIOUS (>=32 chars, different from SECRET_KEY)")
        if len(self.METRICS_TOKEN) < 16:
            missing.append("METRICS_TOKEN (>=16 chars)")
        if not self.allowed_hosts or "*" in self.allowed_hosts:
            missing.append("ALLOWED_HOSTS (explicit hostnames, no '*')")
        if "*" in self.cors_origins:
            missing.append("CORS_ALLOWED_ORIGINS (no '*')")
        if not self.MINIO_ACCESS_KEY:
            missing.append("MINIO_ACCESS_KEY")
        if not self.MINIO_SECRET_KEY:
            missing.append("MINIO_SECRET_KEY")
        if not (self.MSG91_AUTH_KEY and self.MSG91_OTP_TEMPLATE_ID):
            missing.append("MSG91_AUTH_KEY/MSG91_OTP_TEMPLATE_ID")
        if not self.EMAIL_SCRIPT_URL.startswith("https://script.google.com/"):
            missing.append("EMAIL_SCRIPT_URL (https://script.google.com/.../exec)")
        if len(self.EMAIL_SCRIPT_SECRET) < 32:
            missing.append("EMAIL_SCRIPT_SECRET (>=32 chars)")
        if "perichain_app_secret" in self.DATABASE_URL:
            missing.append("DATABASE_URL (non-default runtime credential)")
        if "perichain_secret" in self.DATABASE_ADMIN_URL:
            missing.append("DATABASE_ADMIN_URL (non-default admin credential)")
        if missing:
            raise ValueError(f"Production requires secure configuration: {', '.join(missing)}")
        return self

    @property
    def is_production(self) -> bool:
        return self.APP_ENV == "production"

    @property
    def is_hardened(self) -> bool:
        """staging is validated exactly like production."""
        return self.APP_ENV in HARDENED_ENVIRONMENTS

    @property
    def allows_dev_otp(self) -> bool:
        """Mock OTP adapter and ``dev_code`` in responses: local/test only."""
        return self.APP_ENV in {"local", "test"} and self.APP_DEBUG

    @property
    def allowed_hosts(self) -> list[str]:
        return _csv(self.ALLOWED_HOSTS)

    @property
    def cors_origins(self) -> list[str]:
        return _csv(self.CORS_ALLOWED_ORIGINS)

    @property
    def trusted_proxy_networks(self) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        return [ipaddress.ip_network(c, strict=False) for c in _csv(self.TRUSTED_PROXY_CIDRS)]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings accessor; avoids re-reading the environment on every import."""
    return Settings()  # type: ignore[call-arg]  # APP_ENV is required and comes from the environment


settings = get_settings()
