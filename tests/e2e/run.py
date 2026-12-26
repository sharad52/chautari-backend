"""The frontend's own end-to-end tests against this backend: `make e2e`.

Starts everything it needs in throwaway containers and on free ports, builds a copy of the
frontend with API_MODE=http, and runs its Playwright tests. It never writes to the frontend,
to `.env` or to any other database, and stops what it started, also after a failure.
Extra arguments go to Playwright: `make e2e args="payment --project=desktop"`.
"""

import argparse
import asyncio
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import func, make_url, select
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer
from testcontainers.core.container import DockerContainer

from app.core.config import Settings
from app.core.db import Database
from app.core.services import build_services
from tests.contract import ROOT
from tests.e2e import accounts
from tests.e2e.adapt import adapt
from tests.integration.conftest import MINIO_IMAGE, POSTGRES_IMAGE, REDIS_IMAGE

FRONTEND = Path(os.environ.get("FRONTEND_DIR", ROOT.parent / "chautari-frontend"))
MAILPIT_IMAGE = "axllent/mailpit:v1.35.1"
# Private or large, and not needed to build.
LEAVE_OUT = shutil.ignore_patterns(
    "node_modules", ".git", ".env*", ".next", "test-results", "playwright-report", "cache"
)
SECRETS = (
    "FRONTEND_SERVICE_TOKEN",
    "SESSION_TOKEN_KEY",
    "MFA_ENCRYPTION_KEY",
    "PAYMENT_WEBHOOK_SECRET",
    "S3_SECRET_ACCESS_KEY",
)
Env = dict[str, str]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def say(message: str) -> None:
    print(f"[e2e] {message}", flush=True)  # noqa: T201


def wait_for(url: str, seconds: int = 60) -> None:
    """The test payment page signs its own certificate."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if httpx.get(url, verify=False, timeout=30).is_success:  # noqa: S501
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    msg = f"No answer from {url}"
    raise RuntimeError(msg)


@contextmanager
def program(
    name: str, command: list[str], env: Env, logs: Path, cwd: Path = ROOT
) -> Iterator[None]:
    """Run a server in a process group of its own, and stop the whole group."""
    with (logs / f"{name}.log").open("w") as log:
        process = subprocess.Popen(  # noqa: S603
            command, env=env, cwd=cwd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True
        )
        try:
            yield
        finally:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(process.pid, sig)
                    process.wait(15)
                    break
                except subprocess.TimeoutExpired:
                    continue
                except ProcessLookupError:
                    break


def backend_env(stack: ExitStack, site: str) -> Env:
    """Containers, and the settings that point at them. Nothing comes from `.env`: every
    variable the app reads is set here."""
    user, password = secrets.token_hex(8), secrets.token_urlsafe(24)
    postgres = stack.enter_context(
        PostgresContainer(
            POSTGRES_IMAGE,
            username="e2e",
            password=secrets.token_hex(16),
            dbname=accounts.DATABASE,
            driver="asyncpg",
        ).with_command("postgres -c fsync=off -c full_page_writes=off")
    )
    redis = stack.enter_context(RedisContainer(REDIS_IMAGE))
    minio = stack.enter_context(
        DockerContainer(MINIO_IMAGE)
        .with_env("MINIO_ROOT_USER", user)
        .with_env("MINIO_ROOT_PASSWORD", password)
        .with_command("server /data")
        .with_exposed_ports(9000)
    )
    mailpit = stack.enter_context(DockerContainer(MAILPIT_IMAGE).with_exposed_ports(1025, 8025))
    storage = f"http://localhost:{minio.get_exposed_port(9000)}"
    wait_for(f"{storage}/minio/health/ready")
    wait_for(f"http://localhost:{mailpit.get_exposed_port(8025)}/readyz")
    return {
        "APP_ENV": "development",
        "FRONTEND_URL": site,
        "FRONTEND_SERVICE_TOKEN": secrets.token_urlsafe(40),
        "SESSION_TOKEN_KEY": secrets.token_urlsafe(40),
        "MFA_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "DATABASE_URL": postgres.get_connection_url(),
        "REDIS_URL": f"redis://localhost:{redis.get_exposed_port(6379)}/0",
        "S3_ENDPOINT_URL": storage,
        "S3_PUBLIC_URL": f"{storage}/chautari-media",
        "S3_BUCKET": "chautari-media",
        "S3_ACCESS_KEY_ID": user,
        "S3_SECRET_ACCESS_KEY": password,
        "SMTP_HOST": "localhost",
        "SMTP_PORT": str(mailpit.get_exposed_port(1025)),
        "SMTP_USERNAME": "",
        "SMTP_PASSWORD": "",
        "SMTP_SECURITY": "none",
        "PAYMENT_PROVIDER": "mock",
        "PAYMENT_WEBHOOK_SECRET": secrets.token_urlsafe(40),
        "PAYMENT_CHECKOUT_HOSTS": "checkout.localhost",
        "MOCK_CHECKOUT_URL": "https://checkout.localhost",
        "REVALIDATE_URL": "",
        "REVALIDATE_SECRET": "",
    }


async def _add_accounts() -> None:
    settings = Settings(_env_file=None)  # only the environment
    database = Database.from_settings(settings)
    try:
        async with database.sessionmaker() as session:
            name = str(await (await session.connection()).scalar(select(func.current_database())))
            await accounts.add_accounts(session, build_services(settings), settings, database=name)
            await session.commit()
    finally:
        await database.dispose()


def copy_frontend(to: Path) -> None:
    shutil.copytree(FRONTEND, to, ignore=LEAVE_OUT, dirs_exist_ok=True)
    # Links to the same files: quick, and a folder inside the copy, as the build wants.
    shutil.copytree(
        FRONTEND / "node_modules",
        to / "node_modules",
        symlinks=True,
        copy_function=lambda a, b: os.link(a, b, follow_symlinks=False),
        ignore=lambda _folder, names: [n for n in names if n == ".cache"],
    )
    adapt(to)
    shutil.copy(ROOT / "tests/e2e/playwright.config.ts", to / "backend.playwright.config.ts")
    shutil.copy(ROOT / "tests/e2e/switch-over.spec.ts", to / "e2e" / "switch-over.spec.ts")


def run(command: list[str], env: Env, cwd: Path, log: Path) -> None:
    with log.open("a") as out:
        done = subprocess.run(  # noqa: S603
            command, env=env, cwd=cwd, stdout=out, stderr=subprocess.STDOUT, check=False
        )
    if done.returncode:
        tail = "\n".join(log.read_text().splitlines()[-25:])
        msg = f"{' '.join(command)} failed:\n{tail}"
        raise RuntimeError(msg)


TOKEN = re.compile(r"hst_[a-z]{2}_[\w-]{10,}")  # of sessions, sign-ins, verification, resets


def leaks(logs: Path, secret: list[str]) -> list[str]:
    """The names of the logs that hold a secret, a password or a token."""
    texts = {path.name: path.read_text() for path in logs.glob("*.log")}
    return [
        name for name, text in texts.items() if TOKEN.search(text) or any(x in text for x in secret)
    ]


def stop(number: int, _frame: object) -> None:
    """A closed terminal must stop the servers too, as Ctrl+C does."""
    raise SystemExit(128 + number)


def main() -> int:
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--part", help="1/2 or 2/2: one half of the tests")
    parser.add_argument("--logs", type=Path, help="keep the logs here")
    options, playwright = parser.parse_known_args()
    if options.part and not re.fullmatch(r"[1-9]/[1-9]", options.part):
        parser.error("--part is written as 1/2")

    basic = {k: os.environ[k] for k in ("PATH", "HOME", "LD_LIBRARY_PATH") if k in os.environ}
    api_port, checkout_port, web_port = free_port(), free_port(), free_port()
    site, api = f"http://localhost:{web_port}", f"http://127.0.0.1:{api_port}"
    with ExitStack() as stack:
        work = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="chautari-e2e-")))
        logs = options.logs or work / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        empty = work / "empty"  # the servers run here, where there is no `.env`
        empty.mkdir()
        say("containers")
        settings = backend_env(stack, site)
        env = basic | settings
        say("database, bucket, demo content, accounts")
        run(["alembic", "upgrade", "head"], env, ROOT, logs / "setup.log")
        run(["chautari", "storage:setup"], env, empty, logs / "setup.log")
        run(["chautari", "seed"], env, ROOT, logs / "setup.log")
        os.environ.update(settings)
        asyncio.run(_add_accounts())
        checkout = ["dev:checkout", "--port", str(checkout_port), "--api-url", api]
        for name, command in {
            "api": ["api", "--port", str(api_port)],
            "worker": ["worker"],
            "checkout": checkout,
        }.items():
            stack.enter_context(program(name, ["chautari", *command], env, logs, empty))
        wait_for(f"{api}/health/ready")
        wait_for(f"https://localhost:{checkout_port}/health")
        say("the frontend: copy and production build")
        web = work / "frontend"
        copy_frontend(web)
        web_env = basic | {
            "API_MODE": "http",
            "BACKEND_URL": f"{api}/api/v1",
            "BFF_API_KEY": settings["FRONTEND_SERVICE_TOKEN"],
            "CSRF_SECRET": secrets.token_urlsafe(40),
            "PAYMENT_CHECKOUT_HOSTS": "checkout.localhost",
            "NEXT_PUBLIC_SITE_URL": site,
            "MEDIA_URL": settings["S3_PUBLIC_URL"],  # read by a fix in adapt.py
            "NEXT_TELEMETRY_DISABLED": "1",
        }
        run(["npx", "next", "build"], web_env, web, logs / "build.log")
        stack.enter_context(
            program("web", ["npx", "next", "start", "-p", str(web_port)], web_env, logs, web)
        )
        wait_for(f"{site}/robots.txt")
        say("tests")
        shard = [f"--shard={options.part}"] if options.part else []
        command = ["npx", "playwright", "test", "-c", "backend.playwright.config.ts"]
        tests = subprocess.run(  # noqa: S603
            [*command, *shard, *playwright],
            cwd=web,
            env=basic
            | {
                "E2E_URL": site,
                "E2E_CHECKOUT_PORT": str(checkout_port),
                "E2E_API": f"{api}/api/v1",
                "E2E_KEY": settings["FRONTEND_SERVICE_TOKEN"],
            },
            check=False,
        )
        password = make_url(settings["DATABASE_URL"]).password
        found = leaks(
            logs,
            [settings[name] for name in SECRETS]
            + [str(password), web_env["CSRF_SECRET"]]
            + [accounts.VISITOR_PASSWORD, accounts.ADMIN_PASSWORD, accounts.ADMIN_SECRET],
        )
        say(f"secrets in the logs: {', '.join(found) or 'none'}")
        return 1 if tests.returncode or found else 0


if __name__ == "__main__":
    sys.exit(main())
