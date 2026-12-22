"""Real PostgreSQL and Redis, started once per test run by Testcontainers.

The images match docker-compose.yml. Every test in this folder is marked
`integration`.
"""

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass

import httpx
import pytest
from alembic import command
from redis.asyncio import Redis
from sqlalchemy import text
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer

import app.models  # noqa: F401  # registers every table on Base.metadata
from app.core.clock import SystemClock
from app.core.config import Settings
from app.core.db import Base, Database
from app.core.mail import EmailMessage
from app.core.outbox import OutboxDeps, drain_outbox
from app.core.passwords import PasswordHasher
from app.core.redis import create_redis
from app.core.services import Services
from app.main import create_app
from tests.helpers import (
    FakeClock,
    RecordingMailer,
    StaticBreachChecker,
    alembic_config,
    bff_headers,
    make_settings,
    random_secret,
    running_client,
)

POSTGRES_IMAGE = "postgres:18.7-trixie"
REDIS_IMAGE = "redis:8.12.2-trixie"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "/integration/" in str(item.path):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    with PostgresContainer(
        POSTGRES_IMAGE,
        username="chautari",
        password=random_secret(),
        dbname="chautari_test",
        driver="asyncpg",
    ) as container:
        yield container.get_connection_url()


@pytest.fixture(scope="session")
def redis_url() -> Iterator[str]:
    with RedisContainer(REDIS_IMAGE) as container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(6379)
        yield f"redis://{host}:{port}/0"


@pytest.fixture(scope="session")
def integration_settings(postgres_url: str, redis_url: str) -> Settings:
    return make_settings(database_url=postgres_url, redis_url=redis_url)


@pytest.fixture
async def redis_client(integration_settings: Settings) -> AsyncIterator[Redis]:
    """A Redis client on an empty database."""
    client = create_redis(integration_settings)
    await client.flushdb()
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture
async def client(integration_settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    async with running_client(create_app(integration_settings)) as c:
        yield c


@pytest.fixture(scope="session")
def migrated(integration_settings: Settings) -> Settings:
    """The test database upgraded to the latest migration, once per run."""
    command.upgrade(alembic_config(str(integration_settings.database_url)), "head")
    return integration_settings


@pytest.fixture
async def db(migrated: Settings) -> AsyncIterator[Database]:
    """The migrated database with every table emptied before the test."""
    database = Database.from_settings(migrated)
    tables = ", ".join(f'"{table.name}"' for table in reversed(Base.metadata.sorted_tables))
    async with database.engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    try:
        yield database
    finally:
        await database.dispose()


@pytest.fixture
def mailer() -> RecordingMailer:
    return RecordingMailer()


@pytest.fixture
def outbox_deps(migrated: Settings, mailer: RecordingMailer) -> OutboxDeps:
    return OutboxDeps(mailer=mailer, settings=migrated, clock=SystemClock())


@dataclass
class Api:
    """The app on real PostgreSQL and Redis, called as the Next.js server calls it."""

    client: httpx.AsyncClient
    clock: FakeClock
    breach: StaticBreachChecker
    settings: Settings
    db: Database
    mailer: RecordingMailer
    deps: OutboxDeps
    services: Services

    async def deliver(self) -> list[EmailMessage]:
        """Run the outbox relay as the worker would; the emails it sent."""
        before = len(self.mailer.sent)
        await drain_outbox(self.db, self.deps)
        return self.mailer.sent[before:]


@pytest.fixture
async def api(
    db: Database, redis_client: Redis, migrated: Settings, mailer: RecordingMailer
) -> AsyncIterator[Api]:
    """A fresh database and Redis, a hand-moved clock, and the BFF key on every call."""
    clock = FakeClock()
    breach = StaticBreachChecker()
    services = Services(
        clock=clock,
        hasher=PasswordHasher(
            time_cost=migrated.password_hash_time_cost,
            memory_kib=migrated.password_hash_memory_kib,
        ),
        breach_checker=breach,
    )
    async with running_client(create_app(migrated, services=services)) as client:
        client.headers.update(bff_headers(migrated))
        deps = OutboxDeps(mailer=mailer, settings=migrated, clock=clock)
        yield Api(client, clock, breach, migrated, db, mailer, deps, services)


VISITOR_PASSWORD = "correct horse battery staple"


@dataclass
class VerifiedVisitor:
    id: str
    email: str
    password: str
    access_token: str
    refresh_token: str

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}"}


async def make_verified_visitor(
    api: Api, email: str = "asha@example.com", password: str = VISITOR_PASSWORD
) -> VerifiedVisitor:
    """Sign up, deliver the email and follow its link, as a person would."""
    body = {
        "fullName": "Asha Karki",
        "email": email,
        "phone": "+9779800000000",
        "country": "NP",
        "password": password,
        "acceptTerms": True,
        "termsVersion": "2026-12",
    }
    assert (await api.client.post("/api/v1/auth/signup", json=body)).status_code == 202
    (message,) = await api.deliver()
    token = message.text.split("#token=", 1)[1].split()[0]
    verified = await api.client.post("/api/v1/auth/verify-email", json={"token": token})
    assert verified.status_code == 200
    data = verified.json()
    return VerifiedVisitor(
        data["visitor"]["id"], email, password, data["accessToken"], data["refreshToken"]
    )


@pytest.fixture
async def verified_visitor(api: Api) -> VerifiedVisitor:
    return await make_verified_visitor(api)
