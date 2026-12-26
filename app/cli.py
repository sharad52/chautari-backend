"""Management commands: `chautari --help`."""

import asyncio
import json
from pathlib import Path
from typing import Annotated

import typer
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.modules.admins import commands as admin_commands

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


@app.command()
def seed() -> None:
    """Load demo content. Development only."""
    settings = _load_settings()
    if not settings.is_development:
        typer.echo(f"Refusing to seed with APP_ENV={settings.app_env.value}.", err=True)
        raise typer.Exit(code=1)
    typer.echo("Nothing to seed yet: the content modules do not exist.")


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
