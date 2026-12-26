"""Shared test helpers. Secrets are generated per run, never written in the code."""

import base64
import logging
import secrets
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from alembic.config import Config
from fastapi import FastAPI

from app.core.config import Settings
from app.core.mail import EmailMessage
from tests.contract import check_answer

# Nothing listens on port 1, so connections fail at once.
UNREACHABLE_DATABASE_URL = "postgresql+asyncpg://chautari:unused@127.0.0.1:1/chautari"
UNREACHABLE_REDIS_URL = "redis://127.0.0.1:1/0"


def random_secret() -> str:
    return secrets.token_urlsafe(48)


def random_fernet_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def valid_secrets() -> dict[str, Any]:
    """Every secret set to a strong random value: passes the checks in any environment."""
    return {
        "frontend_service_token": random_secret(),
        "mfa_encryption_key": random_fernet_key(),
        "s3_access_key_id": random_secret(),
        "s3_secret_access_key": random_secret(),
        "payment_webhook_secret": random_secret(),
        "session_token_key": random_secret(),
    }


def database_url_with_password(url: str, password: str) -> str:
    scheme, rest = url.split("://", 1)
    user, host = rest.split("@", 1)
    return f"{scheme}://{user.split(':', 1)[0]}:{password}@{host}"


def bff_headers(settings: Settings) -> dict[str, str]:
    """The header the Next.js server sends on every API call."""
    return {"X-BFF-Key": settings.frontend_service_token.get_secret_value()}


def make_settings(**overrides: Any) -> Settings:
    """Settings for tests: ignores `.env`, defaults to APP_ENV=test with valid secrets."""
    values: dict[str, Any] = {
        "app_env": "test",
        "database_url": database_url_with_password(UNREACHABLE_DATABASE_URL, random_secret()),
        "redis_url": UNREACHABLE_REDIS_URL,
        # Cheap Argon2 and no outside calls, so tests stay fast and offline.
        "password_hash_time_cost": 1,
        "password_hash_memory_kib": 8192,
        "breach_check_enabled": False,
        **valid_secrets(),
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def production_settings(**overrides: Any) -> Settings:
    """Settings that pass every production check, with `overrides` applied."""
    values: dict[str, Any] = {
        "app_env": "production",
        "payment_provider": "real",
        "smtp_security": "starttls",
        "s3_public_url": "https://media.example.com",
    }
    values.update(overrides)
    return make_settings(**values)


class FakeClock:
    """A clock the test moves by hand."""

    def __init__(self, now: datetime | None = None) -> None:
        self._now = now or datetime(2027, 3, 1, 6, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, **delta: float) -> None:
        self._now += timedelta(**delta)


class StaticBreachChecker:
    """Reports exactly the given passwords as breached."""

    def __init__(self, breached: set[str] | None = None) -> None:
        self.breached = breached or set()

    async def is_breached(self, password: str) -> bool:
        return password in self.breached


class RecordingMailer:
    """Keeps sent emails in memory instead of sending them."""

    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []

    async def send(self, message: EmailMessage) -> None:
        self.sent.append(message)


def alembic_config(url: str) -> Config:
    """Alembic pointed at `url`, without reconfiguring the test run's logging."""
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    config.attributes["configure_logger"] = False
    return config


@asynccontextmanager
async def running_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """An HTTP client for `app`, with its lifespan (startup and shutdown) running."""
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            event_hooks={"response": [check_answer]},
        ) as client:
            yield client


@contextmanager
def captured_logs() -> Iterator[list[dict[str, Any]]]:
    """What the app logs meanwhile, as it is written: after the redaction. Not structlog's
    own `capture_logs`: that sees nothing from loggers that were used before."""
    seen: list[dict[str, Any]] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record.msg if isinstance(record.msg, dict) else {"event": str(record.msg)})

    keep = Keep()
    logging.getLogger().addHandler(keep)
    try:
        yield seen
    finally:
        logging.getLogger().removeHandler(keep)
