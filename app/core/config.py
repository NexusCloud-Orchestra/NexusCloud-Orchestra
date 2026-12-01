import ipaddress
import uuid
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


@lru_cache
def parse_trusted_proxies(raw: str) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """Parse the comma-separated proxy list once per distinct value."""
    networks = []
    for entry in (part.strip() for part in raw.split(",")):
        if not entry:
            continue
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            raise ValueError(f"TRUSTED_PROXIES contains an invalid IP or CIDR: {entry}") from None
    return tuple(networks)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_NAME: str = "NexusCloud"
    ENVIRONMENT: str = "development"
    SENTRY_DSN: str = ""
    SENTRY_TRACES_SAMPLE_RATE: float = 0.0
    DEBUG: bool = False
    DATABASE_URL: str = "postgresql+asyncpg://nexuscloud:nexuscloud@localhost:5432/nexuscloud"
    REDIS_URL: str = "redis://localhost:6379/0"
    TRUSTED_PROXIES: str = "127.0.0.1"
    SECRET_KEY: str = ""
    ENCRYPTION_KEY: str = ""
    PUBLIC_API_URL: str = "http://localhost:7575"
    CORS_ORIGINS: str = "http://localhost:5173"
    # The orphan sweeper only reports unless this is set. Leave it off after restoring a database backup.
    ORPHAN_SWEEP_DELETE: bool = False
    ORPHAN_MIN_AGE_MINUTES: int = Field(default=60, ge=60)
    # How long a failing connection is left out of new uploads; doubles per failure up to the maximum.
    CONNECTION_BACKOFF_SECONDS: int = Field(default=30, ge=1)
    CONNECTION_BACKOFF_MAX_SECONDS: int = Field(default=900, ge=1)
    # Free-tier guard: path to the limits file. Empty means no guard.
    BACKEND_LIMITS_FILE: str = ""
    # Comma-separated user ids that may read the operator endpoints. Empty means nobody.
    ADMIN_USER_IDS: str = ""
    # For a self-hosted instance: raise the free plan's limits. Unset keeps the catalogue's
    # (2 connections, 5 GiB). A value below those stops startup.
    FREE_PLAN_MAX_CONNECTIONS: int | None = None
    FREE_PLAN_MAX_BYTES: int | None = None

    @field_validator("FREE_PLAN_MAX_CONNECTIONS", "FREE_PLAN_MAX_BYTES", mode="before")
    @classmethod
    def empty_is_unset(cls, value):
        return None if isinstance(value, str) and not value.strip() else value
    LOCAL_STORAGE_ENABLED: bool = False
    LOCAL_STORAGE_PATH: str = "storage"
    RESET_TOKEN_TTL_MINUTES: int = 30
    ACCESS_TOKEN_TTL_MINUTES: int = 15
    REFRESH_TOKEN_TTL_DAYS: int = 7
    REFRESH_REUSE_GRACE_SECONDS: int = 30
    COOKIE_SECURE: bool | None = None
    COOKIE_DOMAIN: str | None = None
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = ""
    FRONTEND_URL: str = "http://localhost:5173"

    @property
    def production(self) -> bool:
        return self.ENVIRONMENT == "production"

    @property
    def cookie_secure(self) -> bool:
        return self.production if self.COOKIE_SECURE is None else self.COOKIE_SECURE

    @property
    def trusted_networks(self) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
        return parse_trusted_proxies(self.TRUSTED_PROXIES)

    @property
    def admin_user_ids(self) -> frozenset[uuid.UUID]:
        try:
            return frozenset(uuid.UUID(part.strip()) for part in self.ADMIN_USER_IDS.split(",") if part.strip())
        except ValueError:
            raise ValueError("ADMIN_USER_IDS must be a comma-separated list of user ids") from None

    def assert_safe(self) -> None:
        # Validate in every environment: a typo would otherwise only surface on the first proxied request.
        parse_trusted_proxies(self.TRUSTED_PROXIES)
        _ = self.admin_user_ids  # refuse a typo at startup
        from app.services.catalog import PLANS  # the catalogue reads these settings
        for name, value, normal in (
            ("FREE_PLAN_MAX_CONNECTIONS", self.FREE_PLAN_MAX_CONNECTIONS, PLANS["free"].max_connections),
            ("FREE_PLAN_MAX_BYTES", self.FREE_PLAN_MAX_BYTES, PLANS["free"].max_bytes),
        ):
            if value is not None and value < normal:
                raise ValueError(f"{name} can only raise the free plan's limit: use {normal} or more, or leave it empty")
        if self.BACKEND_LIMITS_FILE:
            from app.services.guard import load_config  # guard reads these settings
            load_config(self.BACKEND_LIMITS_FILE)
        if self.production:
            if len(self.SECRET_KEY) < 32 or len(self.ENCRYPTION_KEY) < 32:
                raise ValueError("Production requires strong SECRET_KEY and ENCRYPTION_KEY")
            if self.SECRET_KEY == self.ENCRYPTION_KEY or "replace_with" in self.SECRET_KEY or "replace_with" in self.ENCRYPTION_KEY:
                raise ValueError("Production secrets must be independent and non-placeholder")
            if self.LOCAL_STORAGE_ENABLED or self.DEBUG:
                raise ValueError("Local storage and debug must be disabled in production")
            if self.COOKIE_SECURE is False:
                raise ValueError("Production requires COOKIE_SECURE to be enabled")
            if not self.PUBLIC_API_URL.startswith("https://"):
                raise ValueError("Production PUBLIC_API_URL must use HTTPS")
            if not self.FRONTEND_URL.startswith("https://"):
                raise ValueError("Production FRONTEND_URL must use HTTPS")
            if "*" in self.CORS_ORIGINS or any(
                not origin.strip().startswith("https://") for origin in self.CORS_ORIGINS.split(",")
            ):
                raise ValueError("Production CORS origins must be explicit HTTPS origins")
            if not self.SMTP_HOST or not self.SMTP_FROM:
                raise ValueError("Production password recovery requires SMTP_HOST and SMTP_FROM")
        if not self.SECRET_KEY or not self.ENCRYPTION_KEY:
            raise ValueError("SECRET_KEY and ENCRYPTION_KEY must be configured")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
