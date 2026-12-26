import json

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from tests.helpers import (
    UNREACHABLE_DATABASE_URL,
    database_url_with_password,
    make_settings,
    production_settings,
    random_secret,
)

SECRET_FIELDS = [
    ("frontend_service_token", "FRONTEND_SERVICE_TOKEN"),
    ("mfa_encryption_key", "MFA_ENCRYPTION_KEY"),
    ("s3_access_key_id", "S3_ACCESS_KEY_ID"),
    ("s3_secret_access_key", "S3_SECRET_ACCESS_KEY"),
    ("payment_webhook_secret", "PAYMENT_WEBHOOK_SECRET"),
    ("session_token_key", "SESSION_TOKEN_KEY"),
]
NON_DEVELOPMENT = ["test", "staging", "production"]


def placeholders() -> dict[str, str]:
    return {
        "database_url": database_url_with_password(UNREACHABLE_DATABASE_URL, "change-me"),
        **{field: "change-me" for field, _ in SECRET_FIELDS},
    }


def test_development_accepts_placeholders() -> None:
    settings = make_settings(app_env="development", **placeholders())
    assert settings.is_development
    assert len(settings.placeholder_secrets()) == 7


@pytest.mark.parametrize("env", NON_DEVELOPMENT)
@pytest.mark.parametrize(("field", "name"), SECRET_FIELDS)
@pytest.mark.parametrize("bad_value", ["change-me", "CHANGE-ME-later", "", "   "])
def test_outside_development_rejects_missing_or_placeholder_secret(
    env: str, field: str, name: str, bad_value: str
) -> None:
    overrides = {"app_env": env, field: bad_value}
    if env == "production":
        overrides["payment_provider"] = "real"
    with pytest.raises(ValidationError, match=name):
        make_settings(**overrides)


@pytest.mark.parametrize("env", NON_DEVELOPMENT)
def test_outside_development_rejects_placeholder_database_password(env: str) -> None:
    url = database_url_with_password(UNREACHABLE_DATABASE_URL, "change-me")
    with pytest.raises(ValidationError, match="DATABASE_URL password"):
        make_settings(app_env=env, database_url=url, payment_provider="real")


@pytest.mark.parametrize(
    "field", ["frontend_service_token", "payment_webhook_secret", "session_token_key"]
)
def test_short_shared_secret_is_rejected(field: str) -> None:
    with pytest.raises(ValidationError, match="at least 32 characters"):
        make_settings(**{field: "short-but-not-a-placeholder"})


def test_invalid_fernet_key_is_rejected() -> None:
    with pytest.raises(ValidationError, match="not a valid Fernet key"):
        make_settings(mfa_encryption_key=random_secret())


def test_mock_payments_refused_in_production() -> None:
    with pytest.raises(ValidationError, match="PAYMENT_PROVIDER=mock"):
        production_settings(payment_provider="mock")


def test_valid_production_settings_load() -> None:
    settings = production_settings()
    assert settings.is_production
    assert settings.configuration_problems() == []


def test_production_refuses_plain_smtp() -> None:
    with pytest.raises(ValidationError, match="SMTP_SECURITY=none"):
        production_settings(smtp_security="none")


def test_staging_allows_plain_smtp() -> None:
    assert make_settings(app_env="staging", smtp_security="none").smtp_security == "none"


def test_session_lifetimes_default_to_the_approved_values() -> None:
    settings = make_settings()
    assert settings.visitor_session_days == 30
    assert settings.visitor_session_absolute_days == 90


def test_sliding_session_cannot_outlast_the_absolute_limit() -> None:
    with pytest.raises(ValidationError, match="VISITOR_SESSION_DAYS"):
        make_settings(visitor_session_days=91, visitor_session_absolute_days=90)


def test_missing_connection_urls_fail_everywhere() -> None:
    values: dict[str, object] = {"app_env": "development", "redis_url": "redis://localhost:6379/0"}
    with pytest.raises(ValidationError, match="database_url"):
        Settings(_env_file=None, **values)  # type: ignore[arg-type]  # deliberately incomplete


def test_redacted_output_contains_no_secret() -> None:
    password = random_secret()
    settings = make_settings(
        database_url=database_url_with_password(UNREACHABLE_DATABASE_URL, password)
    )
    dumped = json.dumps(settings.redacted())
    assert password not in dumped
    for field, _ in SECRET_FIELDS:
        assert getattr(settings, field).get_secret_value() not in dumped
    assert "chautari:***@" in dumped


def test_reads_env_variable_names_from_env_example(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("APP_PORT", "8123")
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_DATABASE_URL)
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6381/0")
    monkeypatch.setenv("MAIL_FROM", "Test <test@example.com>")
    monkeypatch.setenv("ADMIN_IDLE_MINUTES", "10")
    settings = Settings(_env_file=None)
    assert settings.app_port == 8123
    assert settings.mail_from == "Test <test@example.com>"
    assert settings.admin_idle_minutes == 10


def test_production_serves_files_over_https_only() -> None:
    with pytest.raises(ValidationError, match="S3_PUBLIC_URL"):
        production_settings(s3_public_url="http://media.example.com")


def test_the_page_refresh_needs_https_and_a_secret() -> None:
    url, secret = "https://site.example/api/revalidate", "r" * 32
    assert make_settings().revalidate_url == ""
    make_settings(revalidate_url=url, revalidate_secret=secret)
    for wrong in (
        {"revalidate_url": "http://site.example/api/revalidate", "revalidate_secret": secret},
        {"revalidate_url": url},
        {"revalidate_url": url, "revalidate_secret": "short"},
        {"revalidate_url": url, "revalidate_secret": "change-me" * 5},
    ):
        with pytest.raises(ValidationError, match="REVALIDATE_"):
            make_settings(**wrong)
    make_settings(app_env="development", revalidate_url="http://localhost:3000/api/revalidate")
