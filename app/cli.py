"""Management commands: `chautari --help`."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated

import typer
from asyncpg import PostgresError  # type: ignore[import-untyped]
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings, get_settings
from app.core.db import Database
from app.core.errors import AppError
from app.core.logging import configure_logging
from app.core.services import build_services
from app.modules.admins import commands as admin_commands
from app.seed import SeedService

app = typer.Typer(help="Chautari backend management commands.", no_args_is_help=True)
admin_commands.register(app)

DEFAULT_OPENAPI_PATH = Path("docs/api/openapi.generated.json")


def _load_settings() -> Settings:
    try:
        return get_settings()
    except ValidationError as exc:
        # Show which settings are wrong without echoing their values.
        typer.echo("Configuration is invalid:", err=True)
        for error in exc.errors():
            location = ".".join(str(p) for p in error["loc"]) or "settings"
            typer.echo(f"  - {location}: {error['msg']}", err=True)
        raise typer.Exit(code=1) from None


@app.command()
def api(
    host: Annotated[str, typer.Option(help="Interface to bind.")] = "127.0.0.1",
    port: Annotated[int | None, typer.Option(help="Port; defaults to APP_PORT.")] = None,
    reload: Annotated[bool, typer.Option(help="Reload on code changes.")] = False,
) -> None:
    """Serve the API with Uvicorn."""
    import uvicorn  # noqa: PLC0415  # keep CLI start-up fast

    settings = _load_settings()
    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host=host,
        port=port or settings.app_port,
        reload=reload,
        log_config=None,  # the app configures logging itself
        proxy_headers=False,  # the client IP is taken from the service-token request only
        server_header=False,
    )


@app.command()
def worker() -> None:
    """Run the SAQ background worker."""
    from saq.worker import start  # noqa: PLC0415

    _load_settings()
    start("app.worker.get_worker_settings")


@app.command("dev:checkout")
def dev_checkout(
    host: Annotated[str, typer.Option(help="Interface to bind.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="The frontend follows port 443 only.")] = 443,
    api_url: Annotated[str | None, typer.Option(help="Where the API runs.")] = None,
) -> None:
    """Serve the test payment page. Development only; no money moves."""
    import tempfile  # noqa: PLC0415
    from urllib.parse import urlsplit  # noqa: PLC0415

    import httpx  # noqa: PLC0415
    import uvicorn  # noqa: PLC0415

    from app.dev.checkout import create_checkout_app, write_certificate  # noqa: PLC0415

    settings = _load_settings()
    api_client = httpx.AsyncClient(
        base_url=api_url or f"http://127.0.0.1:{settings.app_port}", timeout=10
    )
    try:
        checkout = create_checkout_app(settings, api_client)
    except RuntimeError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from None
    name = urlsplit(settings.mock_checkout_url).hostname or "checkout.localhost"
    with tempfile.TemporaryDirectory() as folder:
        certificate, key = write_certificate(Path(folder), name)
        uvicorn.run(
            checkout,
            host=host,
            port=port,
            ssl_certfile=certificate,
            ssl_keyfile=key,
            access_log=False,  # the address holds the payment details
            server_header=False,
        )


@app.command("check-config")
def check_config() -> None:
    """Validate settings and print them with secrets hidden."""
    settings = _load_settings()
    typer.echo(json.dumps(settings.redacted(), indent=2))
    if settings.is_development:
        problems = settings.configuration_problems()
        if problems:
            typer.echo("\nFine for development, but would fail elsewhere:", err=True)
            for problem in problems:
                typer.echo(f"  - {problem}", err=True)


@app.command("storage:setup")
def storage_setup() -> None:
    """Create the S3 bucket if needed and make its media files readable by anyone."""
    from app.core.storage import Storage  # noqa: PLC0415

    settings = _load_settings()

    async def run() -> None:
        storage = Storage(settings)
        try:
            await storage.ensure_bucket()
        finally:
            await storage.close()

    try:
        asyncio.run(run())
    except (BotoCoreError, ClientError) as error:
        # The type only: the message can hold the address and the key id.
        typer.echo(f"Storage did not answer as expected: {type(error).__name__}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Bucket {settings.s3_bucket} is ready.")


SeedFolder = Annotated[
    Path, typer.Option("--from", help="The folder with content.json and photos/.")
]


def _with_seed[Result](
    settings: Settings, folder: Path, action: Callable[[SeedService], Awaitable[Result]]
) -> Result:
    async def run() -> Result:
        database = Database.from_settings(settings)
        services = build_services(settings)
        try:
            async with database.sessionmaker() as session:
                return await action(SeedService(session, services, folder))
        finally:
            await services.storage.close()
            await database.dispose()

    configure_logging(level="WARNING", json=not settings.is_development)
    try:
        return asyncio.run(run())
    except AppError as error:
        problems = [f"{field.path}: {field.message}" for field in error.fields or ()]
        typer.echo("\n".join([str(error), *problems]), err=True)
    except FileNotFoundError as error:
        typer.echo(f"There is no {error.filename}.", err=True)
    except (BotoCoreError, ClientError) as error:
        # The type only: the message can hold the address and the key id.
        typer.echo(f"Storage did not answer as expected: {type(error).__name__}", err=True)
    except (SQLAlchemyError, PostgresError, OSError) as error:
        typer.echo(f"The database did not answer as expected: {type(error).__name__}", err=True)
    raise typer.Exit(code=1)


@app.command()
def seed(folder: SeedFolder = Path("seed")) -> None:
    """Load the frontend's test content. Development only."""
    settings = _load_settings()
    if not settings.is_development:
        typer.echo(f"Refusing to seed with APP_ENV={settings.app_env.value}.", err=True)
        raise typer.Exit(code=1)
    counts = _with_seed(settings, folder, lambda service: service.load())
    if counts:
        typer.echo("Loaded " + ", ".join(f"{count} {name}" for name, count in counts.items()))
    else:
        typer.echo("The content was loaded before: nothing changed.")


@app.command("site:init")
def site_init(folder: SeedFolder = Path("seed")) -> None:
    """Create the first site settings, regions and homepage. Works once, anywhere."""
    _with_seed(_load_settings(), folder, lambda service: service.start_site())
    typer.echo("The site is set up. Change it in the admin panel.")


@app.command()
def openapi(
    output: Annotated[Path, typer.Option(help="Where to write the document.")] = (
        DEFAULT_OPENAPI_PATH
    ),
) -> None:
    """Export the OpenAPI document generated from the code."""
    from app.main import create_app  # noqa: PLC0415

    document = create_app(_load_settings()).openapi()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    typer.echo(f"Wrote {output}")


def main() -> None:
    app()
