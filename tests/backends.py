"""Chooses the database and Redis for the integration tests.

The tests truncate tables and flush Redis, so they only ever run on a database whose
name says it is for tests. A URL that names any other database is refused when it was
given on purpose. DATABASE_URL in `.env` is the database of the app and holds data to
keep: the tests never use it, whatever its name is. Without a database of their own they
start containers.
"""

import os
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import make_url

# The integration tests can run as two halves at once ("1" and "2"). Each half has its own
# schema in the test database and its own Redis database, so they cannot meet.
HALF = os.environ.get("CHAUTARI_TEST_HALF")
SECOND_HALF_SCHEMA = "chautari_second_half"
TEST_SCHEMA = SECOND_HALF_SCHEMA if HALF == "2" else "public"
# The development app and worker use database 0 of the same Redis server.
TEST_REDIS_DATABASE = "14" if HALF == "2" else "15"
DOTENV_VARIABLE = "CHAUTARI_TEST_DOTENV"  # another path, or /dev/null to ignore `.env`

# Holds the reference data of the app. Known by name too: a second checkout has no `.env`.
REFERENCE_DATABASE = "treking_site_test_db"

Env = Mapping[str, str | None]


class UnsafeTestDatabaseError(RuntimeError):
    """The configured database is not a test database."""


def _database_name(url: str) -> str:
    return make_url(url).database or ""


def is_test_database(url: str) -> bool:
    return "test" in _database_name(url).lower().split("_")


def _require_test_database(url: str, variable: str) -> str:
    if not is_test_database(url):
        msg = (
            f"{variable} names the database {_database_name(url)!r}. Integration tests empty "
            "their database, so its name must contain the word 'test', as in 'chautari_test'."
        )
        raise UnsafeTestDatabaseError(msg)
    return url


def choose_database_url(environ: Mapping[str, str], dotenv: Env) -> str | None:
    """The PostgreSQL URL to test on, or None to start a container."""
    for source, variable in (
        (environ, "TEST_DATABASE_URL"),
        (environ, "DATABASE_URL"),
        (dotenv, "TEST_DATABASE_URL"),
    ):
        url = source.get(variable)
        if url:
            return _require_test_database(url, variable)
    return None


def _place(url: str) -> tuple[str | None, int, str | None]:
    parsed = make_url(url)
    host = "localhost" if parsed.host in {"127.0.0.1", "::1"} else parsed.host
    return host, parsed.port or 5432, parsed.database


def keep_off_the_app_database(url: str | None, app: Env) -> str | None:
    """`url`, unless it is the database the app itself uses: that one holds data to keep,
    whatever its name is."""
    if url and _database_name(url) == REFERENCE_DATABASE:
        msg = f"The tests empty their database, and {REFERENCE_DATABASE!r} holds data to keep."
        raise UnsafeTestDatabaseError(msg)
    own = app.get("DATABASE_URL")
    if url and own and _place(url) == _place(own):
        msg = "The tests empty their database, and this one is DATABASE_URL in .env."
        raise UnsafeTestDatabaseError(msg)
    return url


def choose_redis_url(environ: Mapping[str, str], dotenv: Env) -> str | None:
    """The Redis URL to test on (always its own logical database), or None for a container."""
    url = environ.get("REDIS_URL") or dotenv.get("REDIS_URL")
    if not url:
        return None
    parsed = make_url(url).set(database=TEST_REDIS_DATABASE)
    return parsed.render_as_string(hide_password=False)


def read_dotenv() -> Env:
    return dotenv_values(Path(os.environ.get(DOTENV_VARIABLE, ".env")))


def configured_database_url() -> str | None:
    chosen = choose_database_url(os.environ, read_dotenv())
    return keep_off_the_app_database(chosen, dotenv_values(".env"))


def configured_redis_url() -> str | None:
    return choose_redis_url(os.environ, read_dotenv())


def describe(url: str | None) -> str:
    """Where a URL points, without its user or password."""
    if url is None:
        return "Testcontainers"
    parsed = make_url(url)
    return f"{parsed.host}:{parsed.port}/{parsed.database}"
