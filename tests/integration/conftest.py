"""Real PostgreSQL and Redis, started once per test run by Testcontainers.

The images match docker-compose.yml. Every test in this folder is marked
`integration`.
"""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer

from redis.asyncio import Redis

from app.core.config import Settings
from app.core.redis import create_redis
from app.main import create_app
from tests.helpers import make_settings, random_secret, running_client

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
