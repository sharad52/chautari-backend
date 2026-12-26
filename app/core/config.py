"""Typed settings, read from the environment and `.env`.

Outside development the app refuses to start when a secret is missing or still a
`change-me` placeholder, so a misconfigured deploy fails at boot, not at first use.
Variables used only by Docker Compose (POSTGRES_*, *_PORT) are ignored here.
"""

import base64
import binascii
from enum import StrEnum
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, PostgresDsn, RedisDsn, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PLACEHOLDER_MARKER = "change-me"
MIN_SHARED_SECRET_LENGTH = 32
FERNET_KEY_BYTES = 32


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    # Application
    app_env: Environment = Environment.DEVELOPMENT
    app_port: int = Field(default=8001, ge=1, le=65535)
    log_level: str = "INFO"
    frontend_url: str = "http://localhost:3000"

    # Connections
    database_url: PostgresDsn
    database_pool_size: int = Field(default=5, ge=1)
    database_max_overflow: int = Field(default=10, ge=0)
    redis_url: RedisDsn

    # Secrets shared with the Next.js server and used for MFA
    frontend_service_token: SecretStr = SecretStr("")
    mfa_encryption_key: SecretStr = SecretStr("")
    # Server key for deriving rotated session tokens and hashing recovery codes. Changing
    # it ends every session and voids every recovery code.
    session_token_key: SecretStr = SecretStr("")

    # Sessions: visitor refresh slides by VISITOR_SESSION_DAYS, never past the absolute limit
    visitor_session_days: int = Field(default=30, ge=1, le=365)
    visitor_session_absolute_days: int = Field(default=90, ge=1, le=365)
    admin_idle_minutes: int = Field(default=15, ge=1, le=60)
    admin_absolute_hours: int = Field(default=8, ge=1, le=24)

    # Passwords: Argon2id cost (defaults are argon2-cffi's RFC 9106 low-memory profile)
    password_hash_time_cost: int = Field(default=3, ge=1, le=10)
    password_hash_memory_kib: int = Field(default=65536, ge=8192, le=1048576)
    # Check new passwords against Have I Been Pwned (only a 5-character hash prefix is sent)
    breach_check_enabled: bool = True

    # S3-compatible storage
    s3_endpoint_url: str | None = None
    s3_region: str = "us-east-1"
    s3_bucket: str = "chautari-media"
    # Where the public reads the bucket: the bucket itself, or a CDN in front of it.
    s3_public_url: str = "http://localhost:9000/chautari-media"
    s3_access_key_id: SecretStr = SecretStr("")
    s3_secret_access_key: SecretStr = SecretStr("")

    # Email
    smtp_host: str = "localhost"
    smtp_port: int = Field(default=1026, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    mail_from: str = "Chautari <no-reply@example.com>"
    # "none" (Mailpit), "starttls" or "tls". Production refuses "none".
    smtp_security: Literal["none", "starttls", "tls"] = "none"

    # Payments
    payment_provider: str = "mock"
    payment_webhook_secret: SecretStr = SecretStr("")
    # People are only ever sent to these host names (comma separated), always with https.
    payment_checkout_hosts: str = "checkout.localhost"
    # Where the test provider for development runs.
    mock_checkout_url: str = "https://checkout.localhost"

    # Ask the frontend to make its public pages again when seats change. Empty: switched off.
    revalidate_url: str = ""
    revalidate_secret: SecretStr = SecretStr("")

    @field_validator("log_level")
    @classmethod
    def _upper_log_level(cls, value: str) -> str:
        level = value.upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"unknown log level {value!r}")
        return level

    @property
    def checkout_hosts(self) -> frozenset[str]:
        hosts = self.payment_checkout_hosts.split(",")
        return frozenset(host.strip().lower() for host in hosts if host.strip())

    @property
    def is_development(self) -> bool:
        return self.app_env is Environment.DEVELOPMENT

    @property
    def is_production(self) -> bool:
        return self.app_env is Environment.PRODUCTION

    def _required_secrets(self) -> dict[str, str]:
        return {
            "DATABASE_URL password": self.database_url.hosts()[0].get("password") or "",
            "FRONTEND_SERVICE_TOKEN": self.frontend_service_token.get_secret_value(),
            "MFA_ENCRYPTION_KEY": self.mfa_encryption_key.get_secret_value(),
            "S3_ACCESS_KEY_ID": self.s3_access_key_id.get_secret_value(),
            "S3_SECRET_ACCESS_KEY": self.s3_secret_access_key.get_secret_value(),
            "PAYMENT_WEBHOOK_SECRET": self.payment_webhook_secret.get_secret_value(),
            "SESSION_TOKEN_KEY": self.session_token_key.get_secret_value(),
        }

    def placeholder_secrets(self) -> list[str]:
        """Names of required secrets that are missing or still a placeholder."""
        return [
            name
            for name, value in self._required_secrets().items()
            if not value.strip() or PLACEHOLDER_MARKER in value.lower()
        ]

    def configuration_problems(self) -> list[str]:
        """Everything that must be fixed before running outside development."""
        placeholders = self.placeholder_secrets()
        problems = [f"{name} is missing or a placeholder" for name in placeholders]
        for name, secret in (
            ("FRONTEND_SERVICE_TOKEN", self.frontend_service_token),
            ("PAYMENT_WEBHOOK_SECRET", self.payment_webhook_secret),
            ("SESSION_TOKEN_KEY", self.session_token_key),
        ):
            value = secret.get_secret_value()
            if name not in placeholders and len(value) < MIN_SHARED_SECRET_LENGTH:
                problems.append(f"{name} must be at least {MIN_SHARED_SECRET_LENGTH} characters")
        key = self.mfa_encryption_key.get_secret_value()
        if key and PLACEHOLDER_MARKER not in key.lower() and not _is_fernet_key(key):
            problems.append("MFA_ENCRYPTION_KEY is not a valid Fernet key")
        if self.is_production and self.payment_provider == "mock":
            problems.append("PAYMENT_PROVIDER=mock is not allowed in production")
        if self.is_production and not self.s3_public_url.startswith("https://"):
            problems.append("S3_PUBLIC_URL must be an https:// address in production")
        if self.revalidate_url:
            shared = self.revalidate_secret.get_secret_value()
            if not self.revalidate_url.startswith("https://"):
                problems.append("REVALIDATE_URL must be an https:// address")
            if len(shared) < MIN_SHARED_SECRET_LENGTH or PLACEHOLDER_MARKER in shared.lower():
                problems.append(
                    f"REVALIDATE_SECRET must be at least {MIN_SHARED_SECRET_LENGTH} characters"
                )
        if self.is_production and self.smtp_security == "none":
            problems.append("SMTP_SECURITY=none is not allowed in production")
        return problems

    @model_validator(mode="after")
    def _sliding_within_absolute(self) -> Self:
        if self.visitor_session_days > self.visitor_session_absolute_days:
            msg = "VISITOR_SESSION_DAYS cannot exceed VISITOR_SESSION_ABSOLUTE_DAYS"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _fail_fast_outside_development(self) -> Self:
        if self.is_development:
            return self
        problems = self.configuration_problems()
        if problems:
            raise ValueError(
                f"refusing to start with APP_ENV={self.app_env.value}: " + "; ".join(problems)
            )
        return self

    @property
    def database_url_redacted(self) -> str:
        host = self.database_url.hosts()[0]
        user = host.get("username") or ""
        auth = f"{user}:***@" if user else ""
        path = self.database_url.path or ""
        return f"{self.database_url.scheme}://{auth}{host.get('host')}:{host.get('port')}{path}"

    def redacted(self) -> dict[str, object]:
        """Settings as a dict that is safe to print or log."""
        data = self.model_dump(mode="json")
        data["database_url"] = self.database_url_redacted
        return data


def _is_fernet_key(value: str) -> bool:
    try:
        return len(base64.urlsafe_b64decode(value.encode())) == FERNET_KEY_BYTES
    except (binascii.Error, ValueError):
        return False


@lru_cache
def get_settings() -> Settings:
    """Load settings once. Tests clear the cache with `get_settings.cache_clear()`."""
    return Settings()
