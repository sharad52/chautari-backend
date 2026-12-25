from collections.abc import Iterator

import pytest

from app.core.config import get_settings
from tests.backends import (
    UnsafeTestDatabaseError,
    configured_database_url,
    configured_redis_url,
    describe,
)


def pytest_report_header() -> str:
    try:
        database = describe(configured_database_url())
    except UnsafeTestDatabaseError:
        database = "refused (not a test database)"
    return f"integration backends: PostgreSQL {database}, Redis {describe(configured_redis_url())}"


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    """Each test loads settings anew, so environment changes do not leak between tests."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
