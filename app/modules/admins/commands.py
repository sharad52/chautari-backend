"""`chautari admin:*`: the only way to create or reset a superadmin (SA-01).

Passwords are typed at a hidden prompt, twice. They are never an option or an
environment variable: both end up in shell history and process lists.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Annotated

import httpx
import typer
from pydantic import ValidationError

from app.core.config import get_settings
from app.core.db import Database
from app.core.logging import configure_logging
from app.core.services import build_services
from app.modules.admins.accounts import AccountError, AdminAccountService

EmailOption = Annotated[str, typer.Option("--email", help="The superadmin's email address.")]

Action = Callable[[AdminAccountService], Awaitable[None]]


async def _with_service(action: Action) -> None:
    settings = get_settings()
    database = Database.from_settings(settings)
    try:
        async with httpx.AsyncClient() as client, database.sessionmaker() as session:
            await action(AdminAccountService(session, build_services(settings, client)))
    finally:
        await database.dispose()


def _run(action: Action, done: str) -> None:
    try:
        configure_logging(level="WARNING", json=not get_settings().is_development)
        asyncio.run(_with_service(action))
    except AccountError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    except ValidationError:
        typer.echo("Configuration is invalid: run `chautari check-config`.", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(done)


def _ask_password() -> str:
    password: str = typer.prompt("Password", hide_input=True, confirmation_prompt=True)
    return password


def create(
    email: EmailOption, name: Annotated[str, typer.Option(help="Name shown in the audit log.")]
) -> None:
    """Create a superadmin. The password is asked for."""
    password = _ask_password()
    _run(
        lambda service: service.create(email, name, password),
        "Created. Sign in and set up the authenticator within 24 hours.",
    )


def reset_password(email: EmailOption) -> None:
    """Set a new password and end every session."""
    password = _ask_password()
    _run(lambda service: service.reset_password(email, password), "Password changed.")


def reset_mfa(email: EmailOption) -> None:
    """Remove the authenticator and recovery codes, for a lost phone."""
    _run(
        lambda service: service.reset_mfa(email),
        "Authenticator removed. Sign in and set up a new one within 24 hours.",
    )


def disable(
    email: EmailOption,
    *,
    force: Annotated[
        bool, typer.Option("--force", help="Even if nobody could sign in afterwards.")
    ] = False,
) -> None:
    """Block a superadmin and end every session."""
    _run(lambda service: service.disable(email, force=force), "Disabled.")


def register(app: typer.Typer) -> None:
    app.command("admin:create")(create)
    app.command("admin:reset-password")(reset_password)
    app.command("admin:reset-mfa")(reset_mfa)
    app.command("admin:disable")(disable)
