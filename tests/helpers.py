"""Shared test helpers. Secrets are generated per run, never written in the code."""

import base64
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI

from app.core.config import Settings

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
        **valid_secrets(),
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@asynccontextmanager
async def running_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """An HTTP client for `app`, with its lifespan (startup and shutdown) running."""
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client
