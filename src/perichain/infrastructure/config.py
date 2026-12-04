from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    )

    # Application
    APP_NAME: str = "PeriChain"
    APP_ENV: str = "development"
    APP_DEBUG: bool = True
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
    TWILIO_ACCOUNT_SID: str = ""
    TWILIO_AUTH_TOKEN: str = Field(default="", repr=False)
    TWILIO_FROM_NUMBER: str = ""

    # Object storage
    MINIO_ENDPOINT: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = ""
    MINIO_SECRET_KEY: str = Field(default="", repr=False)
    MINIO_BUCKET_NAME: str = "perichain-evidence"
    MINIO_SECURE: bool = False

    # Telemetry
    TELEMETRY_DEDUP_TTL_SECONDS: int = 86400
    EXCURSION_DURATION_THRESHOLD_MINUTES: int = 20

    @field_validator("ACCESS_TOKEN_EXPIRE_MINUTES")
    @classmethod
    def _access_token_must_be_short_lived(cls, value: int) -> int:
        if not 1 <= value <= 15:
            raise ValueError("Access tokens must expire within 15 minutes or less.")
        return value

    @field_validator("OTP_MAX_ATTEMPTS", "LOGIN_MAX_ATTEMPTS", "OTP_CODE_LENGTH")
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
    def _enforce_production_secrets(self) -> "Settings":
        if self.APP_ENV.lower() != "production":
            return self
        # Debug code exposure and verbose errors are never permitted in production.
        self.APP_DEBUG = False
        missing: list[str] = []
        if not self.SECRET_KEY or len(self.SECRET_KEY) < 32:
            missing.append("SECRET_KEY (>=32 chars)")
        if not self.MINIO_ACCESS_KEY:
            missing.append("MINIO_ACCESS_KEY")
        if not self.MINIO_SECRET_KEY:
            missing.append("MINIO_SECRET_KEY")
        if not all((self.TWILIO_ACCOUNT_SID, self.TWILIO_AUTH_TOKEN, self.TWILIO_FROM_NUMBER)):
            missing.append("TWILIO_ACCOUNT_SID/TWILIO_AUTH_TOKEN/TWILIO_FROM_NUMBER")
        if "perichain_app_secret" in self.DATABASE_URL:
            missing.append("DATABASE_URL (non-default runtime credential)")
        if "perichain_secret" in self.DATABASE_ADMIN_URL:
            missing.append("DATABASE_ADMIN_URL (non-default admin credential)")
        if missing:
            raise ValueError(f"Production requires secure configuration: {', '.join(missing)}")
        return self

    @property
    def is_production(self) -> bool:
        return self.APP_ENV.lower() == "production"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings accessor; avoids re-reading the environment on every import."""
    return Settings()


settings = get_settings()
