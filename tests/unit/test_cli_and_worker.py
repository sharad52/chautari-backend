from pathlib import Path

import pytest
from typer.testing import CliRunner

from app.cli import app as cli
from app.worker import JOBS, QUEUE_NAME, get_worker_settings, ping
from tests.helpers import UNREACHABLE_DATABASE_URL, UNREACHABLE_REDIS_URL, valid_secrets

runner = CliRunner()


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    """Run CLI commands from an empty folder (no `.env`) with only these variables."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_DATABASE_URL)
    monkeypatch.setenv("REDIS_URL", UNREACHABLE_REDIS_URL)
    for name, value in valid_secrets().items():
        monkeypatch.setenv(name.upper(), value)
    return monkeypatch


def test_seed_refuses_outside_development(env: pytest.MonkeyPatch) -> None:
    env.setenv("APP_ENV", "production")
    env.setenv("PAYMENT_PROVIDER", "real")
    env.setenv("SMTP_SECURITY", "starttls")
    env.setenv("S3_PUBLIC_URL", "https://media.example.com")
    result = runner.invoke(cli, ["seed"])
    assert result.exit_code == 1
    assert "Refusing to seed with APP_ENV=production" in result.output


@pytest.mark.parametrize("command", ["seed", "site:init"])
def test_loading_content_explains_a_database_it_cannot_reach(
    env: pytest.MonkeyPatch, command: str
) -> None:
    env.setenv("APP_ENV", "development")
    folder = Path(__file__).parents[2] / "seed"
    result = runner.invoke(cli, [command, "--from", str(folder)])
    assert result.exit_code == 1
    assert "The database did not answer" in result.output
    assert "unused" not in result.output  # its password


def test_loading_content_explains_a_missing_folder(env: pytest.MonkeyPatch) -> None:
    result = runner.invoke(cli, ["site:init"])
    assert result.exit_code == 1
    assert "content.json" in result.output


def test_check_config_hides_secrets(env: pytest.MonkeyPatch) -> None:
    env.setenv("APP_ENV", "staging")
    result = runner.invoke(cli, ["check-config"])
    assert result.exit_code == 0, result.output
    for name in ("FRONTEND_SERVICE_TOKEN", "MFA_ENCRYPTION_KEY", "PAYMENT_WEBHOOK_SECRET"):
        import os  # noqa: PLC0415

        assert os.environ[name] not in result.output
    assert "unused" not in result.output  # the database password


def test_invalid_config_exits_without_printing_values(env: pytest.MonkeyPatch) -> None:
    env.setenv("APP_ENV", "staging")
    env.setenv("FRONTEND_SERVICE_TOKEN", "change-me")
    result = runner.invoke(cli, ["check-config"])
    assert result.exit_code == 1
    assert "FRONTEND_SERVICE_TOKEN is missing or a placeholder" in result.output


def test_openapi_export_writes_the_document(env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env.setenv("APP_ENV", "development")
    target = tmp_path / "out" / "openapi.json"
    result = runner.invoke(cli, ["openapi", "--output", str(target)])
    assert result.exit_code == 0, result.output
    assert '"/health/ready"' in target.read_text()


def test_worker_settings(env: pytest.MonkeyPatch) -> None:
    env.setenv("APP_ENV", "development")
    settings = get_worker_settings()
    assert settings["queue"].name == QUEUE_NAME
    assert ping in JOBS
    assert settings["functions"] is JOBS


async def test_ping_job() -> None:
    assert await ping({}) == "pong"  # type: ignore[typeddict-item]  # ping ignores its context


def test_storage_setup_reports_a_dead_server_without_its_address(env: pytest.MonkeyPatch) -> None:
    env.setenv("S3_ENDPOINT_URL", "http://127.0.0.1:1")
    result = runner.invoke(cli, ["storage:setup"])
    assert result.exit_code == 1
    assert "Storage did not answer" in result.output
    assert "127.0.0.1" not in result.output
