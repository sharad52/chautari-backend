from collections.abc import Iterator

import pytest

from app.core.config import get_settings


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    """Each test loads settings anew, so environment changes do not leak between tests."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
