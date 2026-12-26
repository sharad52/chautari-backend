"""The commands that manage superadmins (SA-01, SA-07, SA-12). No HTTP endpoint can."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
import typer
from sqlalchemy import text
from typer.testing import CliRunner, Result

from app.cli import app as cli
from app.core.config import Settings
from app.core.db import Database
from app.core.ids import new_id
from app.core.passwords import DisabledBreachChecker

EMAIL = "maya@example.com"
PASSWORD = "a long admin pass phrase"
NEW_PASSWORD = "another long admin phrase"


async def rows(db: Database, query: str) -> list[dict[str, Any]]:
    async with db.engine.connect() as conn:
        return [dict(row) for row in (await conn.execute(text(query))).mappings()]


class Commands:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def run(self, *args: str, typed: str = "") -> Result:
        return await asyncio.to_thread(lambda: CliRunner().invoke(cli, list(args), input=typed))

    async def create(
        self, email: str = EMAIL, password: str = PASSWORD, again: str | None = None
    ) -> Result:
        typed = f"{password}\n{again or password}\n"
        return await self.run("admin:create", "--email", email, "--name", "Maya Rai", typed=typed)

    async def give_sign_in_state(self) -> UUID:
        """An enrolled account with a session, a waiting challenge and a recovery code."""
        (admin,) = await rows(self.db, "SELECT id FROM admin_users")
        values = {"id": new_id(), "admin": admin["id"], "hash": b"x" * 32}
        async with self.db.engine.begin() as conn:
            for statement in (
                "UPDATE admin_users SET totp_secret = 'x', mfa_enrolled_at = now(), "
                "totp_last_step = 5, enrolment_expires_at = NULL",
                "INSERT INTO admin_sessions (id, admin_id, created_at, last_seen_at, "
                "absolute_expires_at, ip_prefix) VALUES (:id, :admin, now(), now(), now(), 'x')",
                "INSERT INTO admin_mfa_challenges (id, admin_id, token_hash, created_at, "
                "expires_at) VALUES (:id, :admin, :hash, now(), now())",
                "INSERT INTO admin_recovery_codes (id, admin_id, code_hash, created_at) "
                "VALUES (:id, :admin, :hash, now())",
            ):
                await conn.execute(text(statement), values if ":" in statement else {})
        admin_id: UUID = admin["id"]
        return admin_id


@pytest.fixture
def commands(db: Database, migrated: Settings, monkeypatch: pytest.MonkeyPatch) -> Commands:
    for name, value in migrated.model_dump().items():
        if value is not None:
            plain = value.get_secret_value() if hasattr(value, "get_secret_value") else value
            monkeypatch.setenv(name.upper(), str(plain))
    return Commands(db)


async def test_create_stores_only_a_hash_and_opens_enrolment_for_24_hours(
    commands: Commands, db: Database
) -> None:
    result = await commands.create(email=" Maya@Example.com ")
    assert result.exit_code == 0, result.output
    assert PASSWORD not in result.output
    (admin,) = await rows(db, "SELECT * FROM admin_users")
    assert (admin["email"], admin["name"], admin["status"]) == (EMAIL, "Maya Rai", "active")
    assert admin["password_hash"].startswith("$argon2id$")
    assert (admin["totp_secret"], admin["mfa_enrolled_at"]) == (None, None)
    left = admin["enrolment_expires_at"] - datetime.now(UTC)
    assert timedelta(hours=23, minutes=59) < left <= timedelta(hours=24)


@pytest.mark.parametrize(
    ("password", "again", "message"),
    [
        (PASSWORD, "something else entirely", "do not match"),
        ("elevenchars", None, "at least 12"),
        ("password123456", None, "data breach"),
    ],
)
async def test_create_refuses_a_bad_password(  # noqa: PLR0913  # fixtures and one case
    commands: Commands,
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    *,
    password: str,
    again: str | None,
    message: str,
) -> None:
    async def is_breached(_self: DisabledBreachChecker, candidate: str) -> bool:
        return candidate == "password123456"

    monkeypatch.setattr(DisabledBreachChecker, "is_breached", is_breached)
    result = await commands.create(password=password, again=again)
    assert result.exit_code == 1
    assert message in result.output
    assert password not in result.output
    assert await rows(db, "SELECT id FROM admin_users") == []


async def test_create_refuses_an_existing_email(commands: Commands, db: Database) -> None:
    await commands.create()
    before = await rows(db, "SELECT * FROM admin_users")
    result = await commands.create(password=NEW_PASSWORD)
    assert result.exit_code == 1
    assert "already exists" in result.output
    assert await rows(db, "SELECT * FROM admin_users") == before


async def test_reset_password_ends_every_session(commands: Commands, db: Database) -> None:
    await commands.create()
    await commands.give_sign_in_state()
    (before,) = await rows(db, "SELECT * FROM admin_users")
    typed = f"{NEW_PASSWORD}\n{NEW_PASSWORD}\n"
    result = await commands.run("admin:reset-password", "--email", EMAIL, typed=typed)
    assert result.exit_code == 0, result.output
    (after,) = await rows(db, "SELECT * FROM admin_users")
    assert after["password_hash"] != before["password_hash"]
    assert after["mfa_enrolled_at"] == before["mfa_enrolled_at"]
    assert await rows(db, "SELECT id FROM admin_sessions WHERE revoked_at IS NULL") == []
    assert await rows(db, "SELECT id FROM admin_mfa_challenges") == []
    assert len(await rows(db, "SELECT id FROM admin_recovery_codes")) == 1


async def test_reset_mfa_clears_everything_and_reopens_enrolment(
    commands: Commands, db: Database
) -> None:
    await commands.create()
    await commands.give_sign_in_state()
    result = await commands.run("admin:reset-mfa", "--email", EMAIL)
    assert result.exit_code == 0, result.output
    (admin,) = await rows(db, "SELECT * FROM admin_users")
    assert (admin["totp_secret"], admin["totp_last_step"], admin["mfa_enrolled_at"]) == (
        None,
        None,
        None,
    )
    assert admin["enrolment_expires_at"] > datetime.now(UTC) + timedelta(hours=23)
    assert await rows(db, "SELECT id FROM admin_sessions WHERE revoked_at IS NULL") == []
    for table in ("admin_mfa_challenges", "admin_recovery_codes"):
        assert await rows(db, f"SELECT id FROM {table}") == []  # noqa: S608


async def test_disabling_the_last_active_admin_needs_force(
    commands: Commands, db: Database
) -> None:
    await commands.create()
    await commands.give_sign_in_state()
    refused = await commands.run("admin:disable", "--email", EMAIL)
    assert refused.exit_code == 1
    assert "--force" in refused.output
    assert await rows(db, "SELECT status FROM admin_users") == [{"status": "active"}]

    await commands.create(email="second@example.com")
    assert (await commands.run("admin:disable", "--email", EMAIL)).exit_code == 0
    (admin,) = await rows(db, f"SELECT status FROM admin_users WHERE email = '{EMAIL}'")  # noqa: S608
    assert admin["status"] == "disabled"
    assert await rows(db, "SELECT id FROM admin_sessions WHERE revoked_at IS NULL") == []

    forced = await commands.run("admin:disable", "--email", "second@example.com", "--force")
    assert forced.exit_code == 0


@pytest.mark.parametrize("command", ["admin:reset-password", "admin:reset-mfa", "admin:disable"])
async def test_unknown_email_is_a_clear_error(commands: Commands, command: str) -> None:
    typed = f"{NEW_PASSWORD}\n{NEW_PASSWORD}\n"
    result = await commands.run(command, "--email", "nobody@example.com", typed=typed)
    assert result.exit_code == 1
    assert "No superadmin" in result.output


async def test_every_command_is_audited_without_the_email(commands: Commands, db: Database) -> None:
    await commands.create()
    typed = f"{NEW_PASSWORD}\n{NEW_PASSWORD}\n"
    await commands.run("admin:reset-password", "--email", EMAIL, typed=typed)
    await commands.run("admin:reset-mfa", "--email", EMAIL)
    await commands.run("admin:disable", "--email", EMAIL, "--force")
    (admin,) = await rows(db, "SELECT id FROM admin_users")
    logs = await rows(db, "SELECT * FROM audit_logs ORDER BY at, id")
    assert [entry["action"] for entry in logs] == [
        "admin.create",
        "admin.password.reset",
        "admin.mfa.reset",
        "admin.disable",
    ]
    for entry in logs:
        assert (entry["actor_label"], entry["outcome"]) == ("System", "success")
        assert (entry["entity_type"], entry["entity_id"]) == ("admin", str(admin["id"]))
        assert EMAIL not in str(entry)


def test_no_command_has_a_password_option() -> None:
    group = typer.main.get_command(cli)
    commands = getattr(group, "commands", {})
    assert {"admin:create", "admin:reset-password", "admin:reset-mfa", "admin:disable"} <= set(
        commands
    )
    for command in commands.values():
        for parameter in command.params:
            assert "password" not in (parameter.name or ""), command.name
