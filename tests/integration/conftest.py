"""Real PostgreSQL and Redis for the whole test run.

They are the ones in the environment or `.env` when those name a test database (see
tests/backends.py), and otherwise containers with the images of docker-compose.yml.
Every test in this folder is marked `integration`.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

import httpx
import pytest
from alembic import command
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import Engine, event, exists, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer
from testcontainers.core.container import DockerContainer

import app.models  # noqa: F401  # registers every table on Base.metadata
from app.core import totp
from app.core.clock import SystemClock
from app.core.config import Settings
from app.core.db import Base, Database
from app.core.mail import EmailMessage
from app.core.outbox import OutboxDeps, drain_outbox
from app.core.passwords import PasswordHasher
from app.core.redis import create_redis
from app.core.services import Services
from app.core.storage import Storage
from app.main import create_app
from app.modules.admins.accounts import AdminAccountService
from app.modules.audit.models import AuditLog
from app.modules.bookings.provider import MockProvider
from tests.backends import (
    HALF,
    TEST_SCHEMA,
    UnsafeTestDatabaseError,
    configured_database_url,
    configured_redis_url,
    describe,
)
from tests.contract import write_seen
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
from tests.integration.provider import SteeredProvider

POSTGRES_IMAGE = "postgres:18.7-trixie"
REDIS_IMAGE = "redis:8.12.2-trixie"
# MinIO no longer publishes images; this mirror of its last release is what development uses.
MINIO_IMAGE = "scnd/minio-mirror:RELEASE.2025-09-07T16-13-09Z"
TEST_RUN_LOCK = 727201

if TYPE_CHECKING:
    from tests.integration.booking_world import Traveller, Trip
    from tests.integration.content_world import World


def pytest_sessionfinish() -> None:
    if HALF:
        write_seen(HALF)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        if "/integration/" in str(item.path):
            item.add_marker(pytest.mark.integration)
    if HALF is not None:  # every other test, so a new test always lands in one of the halves
        start = {"1": 0, "2": 1}[HALF]
        config.hook.pytest_deselected(items=items[1 - start :: 2])
        items[:] = items[start::2]


@event.listens_for(Engine, "do_connect")
def _use_test_schema(_dialect: Any, _record: Any, _args: Any, params: dict[str, Any]) -> None:
    # A test run has nothing to lose in a power cut, so no commit waits for the disk.
    params.setdefault("server_settings", {}).update(
        {"search_path": TEST_SCHEMA, "synchronous_commit": "off"}
    )


@contextmanager
def _exclusive(url: str) -> Iterator[None]:
    """Hold a lock on the database: two runs at once would empty each other's tables."""
    with asyncio.Runner() as runner:
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            connection = runner.run(engine.connect().start())
        except (OSError, SQLAlchemyError) as exc:
            # Exit rather than raise: a traceback would show the URL and its password.
            pytest.exit(f"Cannot connect to {describe(url)}: {type(exc).__name__}", returncode=1)
        try:
            query = text("SELECT pg_try_advisory_lock(:key, hashtext(:schema))")
            lock = {"key": TEST_RUN_LOCK, "schema": TEST_SCHEMA}
            if not runner.run(connection.scalar(query, lock)):
                pytest.exit("Another test run is using this database.", returncode=1)
            yield
        finally:
            runner.run(connection.close())


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    try:
        configured = configured_database_url()
    except UnsafeTestDatabaseError as exc:
        pytest.exit(str(exc), returncode=1)
    if configured is not None:
        with _exclusive(configured):
            yield configured
        return
    with PostgresContainer(
        POSTGRES_IMAGE,
        username="chautari",
        password=random_secret(),
        dbname="chautari_test",
        driver="asyncpg",
    ).with_command("postgres -c fsync=off -c full_page_writes=off") as container:
        yield container.get_connection_url()


@pytest.fixture(scope="session")
def redis_url() -> Iterator[str]:
    configured = configured_redis_url()
    if configured is not None:
        yield configured
        return
    with RedisContainer(REDIS_IMAGE) as container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(6379)
        yield f"redis://{host}:{port}/0"


@pytest.fixture(scope="session")
def storage_settings() -> Iterator[Settings]:
    """A MinIO of our own on a free port, never the developer's."""
    user, password = random_secret()[:20], random_secret()
    container = (
        DockerContainer(MINIO_IMAGE)
        .with_env("MINIO_ROOT_USER", user)
        .with_env("MINIO_ROOT_PASSWORD", password)
        .with_command("server /data")
        .with_exposed_ports(9000)
    )
    with container:
        host, port = container.get_container_host_ip(), container.get_exposed_port(9000)
        endpoint = f"http://{host}:{port}"
        _wait_until_ready(f"{endpoint}/minio/health/ready")
        yield make_settings(
            s3_endpoint_url=endpoint,
            s3_public_url=f"{endpoint}/chautari-media",
            s3_access_key_id=user,
            s3_secret_access_key=password,
        )


def _wait_until_ready(url: str) -> None:
    for _ in range(150):
        try:
            if httpx.get(url, timeout=1).is_success:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.2)
    pytest.exit("MinIO did not start.", returncode=1)


@pytest.fixture(scope="session")
async def storage(storage_settings: Settings) -> AsyncIterator[Storage]:
    client = Storage(storage_settings)
    await client.ensure_bucket()
    yield client
    await client.close()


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


async def _create_schema(url: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {TEST_SCHEMA}"))
    await engine.dispose()


async def _drop_version_table(url: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
        if TEST_SCHEMA != "public":
            await conn.execute(text(f"DROP SCHEMA {TEST_SCHEMA}"))  # fails unless empty
    await engine.dispose()


@pytest.fixture(scope="session")
def migrated(integration_settings: Settings) -> Iterator[Settings]:
    """The test database on the latest migration, and empty again after the run."""
    url = str(integration_settings.database_url)
    config = alembic_config(url)
    asyncio.run(_create_schema(url))
    command.downgrade(config, "base")  # whatever an interrupted run left behind
    command.upgrade(config, "head")
    yield integration_settings
    command.downgrade(config, "base")
    asyncio.run(_drop_version_table(url))


@pytest.fixture
async def db(migrated: Settings) -> AsyncIterator[Database]:
    """The migrated database with every table emptied before the test."""
    database = Database.from_settings(migrated)
    # DELETE, children first: on tables this small it takes 7 ms where TRUNCATE takes 100.
    async with database.engine.begin() as conn:
        # Destinations and routes point at each other.
        await conn.execute(text("UPDATE destinations SET reference_route_id = NULL"))
        for table in reversed(Base.metadata.sorted_tables):
            if table.name != AuditLog.__tablename__:
                await conn.execute(table.delete())
            elif await conn.scalar(select(exists(table.select()))):
                await conn.execute(text("ALTER TABLE audit_logs DISABLE TRIGGER USER"))
                await conn.execute(table.delete())
                await conn.execute(text("ALTER TABLE audit_logs ENABLE TRIGGER USER"))
    try:
        yield database
    finally:
        await database.dispose()


@pytest.fixture
def mailer() -> RecordingMailer:
    return RecordingMailer()


@pytest.fixture
def outbox_deps(migrated: Settings, mailer: RecordingMailer) -> OutboxDeps:
    return OutboxDeps(
        mailer=mailer, settings=migrated, clock=SystemClock(), storage=Storage(migrated)
    )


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
    provider: SteeredProvider

    async def deliver(self) -> list[EmailMessage]:
        """Run the outbox relay as the worker would; the emails it sent."""
        before = len(self.mailer.sent)
        await drain_outbox(self.db, self.deps)
        return self.mailer.sent[before:]

    async def confirm_password(self) -> None:
        """Every signed-in superadmin has just passed the password check again."""
        async with self.db.engine.begin() as conn:
            await conn.execute(
                text("UPDATE admin_sessions SET reauth_until = :until, reauth_method = 'password'"),
                {"until": self.clock.now() + timedelta(minutes=5)},
            )

    async def set_status(self, visitor_id: str, status: str) -> None:
        """Disable or enable a visitor, as the admin panel will."""
        async with self.db.engine.begin() as conn:
            await conn.execute(
                text("UPDATE visitors SET status = :status WHERE id = :id"),
                {"status": status, "id": UUID(visitor_id)},
            )


@pytest.fixture(scope="session")
def shared_app(migrated: Settings) -> FastAPI:
    """Building the app takes longer than most tests. It holds no state of its own: the
    `api` fixture gives it new services and starts and stops it for every test."""
    return create_app(migrated)


@pytest.fixture
async def api(
    db: Database,
    redis_client: Redis,
    migrated: Settings,
    mailer: RecordingMailer,
    shared_app: FastAPI,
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
        storage=Storage(migrated),  # connects to nothing until used
    )
    shared_app.state.services = services
    provider = SteeredProvider(MockProvider(migrated, clock))
    shared_app.state.payment_provider = provider
    async with running_client(shared_app) as client:
        client.headers.update(bff_headers(migrated))
        deps = OutboxDeps(mailer=mailer, settings=migrated, clock=clock, storage=services.storage)
        yield Api(client, clock, breach, migrated, db, mailer, deps, services, provider)


@pytest.fixture
def media_api(api: Api, storage: Storage) -> Api:
    """`api` with a real S3 server behind it."""
    api.services.storage = api.deps.storage = storage
    return api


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
    (message,) = [sent for sent in await api.deliver() if sent.to == email]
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


ADMIN_EMAIL = "maya@example.com"
ADMIN_PASSWORD = "a long admin pass phrase"


async def make_admin(api: Api, email: str = ADMIN_EMAIL, password: str = ADMIN_PASSWORD) -> str:
    """What `chautari admin:create` does. The new superadmin's id."""
    async with api.db.sessionmaker() as session:
        service = AdminAccountService(session, api.services)
        await service.create(email, "Maya Rai", password)
    async with api.db.engine.connect() as conn:
        found = await conn.scalar(
            text("SELECT id FROM admin_users WHERE email = :email"), {"email": email}
        )
    return str(found)


@pytest.fixture
async def admin_id(api: Api) -> str:
    return await make_admin(api)


@dataclass
class EnrolledAdmin:
    """A superadmin who has set up an authenticator and is signed in."""

    id: str
    secret: str
    recovery_codes: list[str]
    access_token: str
    refresh_token: str

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}"}

    def code(self, api: Api) -> str:
        """What the authenticator app shows now."""
        return totp.code_at(self.secret, int(api.clock.now().timestamp()) // totp.STEP_SECONDS)


async def admin_challenge(api: Api, email: str = ADMIN_EMAIL) -> str:
    """The password step. Its short-lived token."""
    body = {"email": email, "password": ADMIN_PASSWORD}
    response = await api.client.post("/api/v1/admin/auth/login", json=body)
    assert response.status_code == 200, response.text
    return str(response.json()["mfaToken"])


async def enrol_admin(api: Api, email: str = ADMIN_EMAIL) -> EnrolledAdmin:
    """Create a superadmin and set up the authenticator, as a person would. Leaves the
    clock one step later, so the authenticator shows a fresh code."""
    created = await make_admin(api, email)
    token = await admin_challenge(api, email)
    start = await api.client.post("/api/v1/admin/auth/mfa/enrol", json={"mfaToken": token})
    assert start.status_code == 200, start.text
    admin = EnrolledAdmin(created, start.json()["secret"], [], "", "")
    done = await api.client.post(
        "/api/v1/admin/auth/mfa/enrol/confirm", json={"mfaToken": token, "code": admin.code(api)}
    )
    assert done.status_code == 200, done.text
    admin.recovery_codes = done.json()["recoveryCodes"]
    admin.access_token = done.json()["accessToken"]
    admin.refresh_token = done.json()["refreshToken"]
    api.clock.advance(seconds=30)
    return admin


@pytest.fixture
async def enrolled_admin(api: Api) -> EnrolledAdmin:
    return await enrol_admin(api)


@pytest.fixture(scope="session")
def admin_snapshot() -> dict[str, Any]:
    return {}


@pytest.fixture
async def signed_in_admin(api: Api, admin_snapshot: dict[str, Any]) -> EnrolledAdmin:
    """An `enrolled_admin` for tests about something else than signing in. The first one
    goes through the real steps; its rows are put back for the others, which saves two
    slow password hashes per test. (The clock starts at the same moment in every test.)"""
    tables = [table for table in Base.metadata.sorted_tables if table.name.startswith("admin_")]
    if not admin_snapshot:
        admin_snapshot["admin"] = await enrol_admin(api)
        async with api.db.engine.connect() as conn:
            admin_snapshot["rows"] = {
                table.name: [dict(row) for row in (await conn.execute(select(table))).mappings()]
                for table in tables
            }
    else:
        async with api.db.engine.begin() as conn:
            for table in tables:
                rows = admin_snapshot["rows"][table.name]
                if rows:
                    await conn.execute(table.insert(), rows)
        api.clock.advance(seconds=30)
    admin: EnrolledAdmin = admin_snapshot["admin"]
    return admin


@pytest.fixture
async def site(api: Api) -> str:
    """Settings, two regions and the homepage. The hero image's id."""
    from tests.integration.content_data import start_site  # noqa: PLC0415  # it imports this file

    return await start_site(api)


@pytest.fixture
def world(api: Api, signed_in_admin: EnrolledAdmin) -> "World":
    from tests.integration.content_world import World  # noqa: PLC0415  # it imports this file

    return World(api, signed_in_admin)


@pytest.fixture
async def trip(world: "World", site: str) -> "Trip":  # the regions come first
    from tests.integration.booking_world import make_trip  # noqa: PLC0415  # it imports this file

    return await make_trip(world)


@pytest.fixture
def traveller(api: Api, verified_visitor: VerifiedVisitor) -> "Traveller":
    from tests.integration.booking_world import Traveller  # noqa: PLC0415  # it imports this file

    return Traveller(api, verified_visitor)
