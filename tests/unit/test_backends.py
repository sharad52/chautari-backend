"""Which database and Redis the integration tests may use. They truncate tables and
flush Redis, so a development database must never be chosen."""

import pytest

from tests.backends import (
    TEST_REDIS_DATABASE,
    UnsafeTestDatabaseError,
    choose_database_url,
    choose_redis_url,
    is_test_database,
    keep_off_the_app_database,
)

TEST = "postgresql+asyncpg://u:p@localhost:5433/treking_site_test_db"
DEV = "postgresql+asyncpg://u:p@localhost:5435/chautari"


@pytest.mark.parametrize(
    ("name", "safe"),
    [
        ("treking_site_test_db", True),
        ("chautari_test", True),
        ("chautari", False),
        ("latest", False),
        ("contest_db", False),
        ("", False),
    ],
)
def test_only_names_with_the_word_test_are_safe(name: str, safe: bool) -> None:
    assert is_test_database(f"postgresql+asyncpg://u:p@h/{name}") is safe


def test_process_environment_wins_over_dotenv() -> None:
    other = TEST.replace("treking_site", "other")
    assert choose_database_url({"DATABASE_URL": other}, {"TEST_DATABASE_URL": TEST}) == other


def test_test_database_url_wins_over_database_url() -> None:
    both = {"DATABASE_URL": DEV, "TEST_DATABASE_URL": TEST}
    assert choose_database_url(both, {}) == TEST
    assert choose_database_url({}, both) == TEST


def test_dotenv_development_database_falls_back_to_containers() -> None:
    assert choose_database_url({}, {"DATABASE_URL": DEV}) is None


def test_nothing_set_falls_back_to_containers() -> None:
    assert choose_database_url({}, {}) is None
    assert choose_database_url({"DATABASE_URL": ""}, {"DATABASE_URL": None}) is None


@pytest.mark.parametrize(
    ("environ", "dotenv"),
    [
        ({"DATABASE_URL": DEV}, {}),
        ({"TEST_DATABASE_URL": DEV}, {}),
        ({}, {"TEST_DATABASE_URL": DEV}),
    ],
)
def test_explicit_development_database_is_refused(
    environ: dict[str, str], dotenv: dict[str, str | None]
) -> None:
    with pytest.raises(UnsafeTestDatabaseError):
        choose_database_url(environ, dotenv)


def test_refusal_names_the_database_but_not_the_password() -> None:
    url = DEV.replace(":p@", ":hunter2hunter2@")
    with pytest.raises(UnsafeTestDatabaseError) as caught:
        choose_database_url({"DATABASE_URL": url}, {})
    assert "chautari" in str(caught.value)
    assert "hunter2" not in str(caught.value)


def test_redis_never_uses_the_development_database() -> None:
    env = {"REDIS_URL": "redis://localhost:6381/0"}
    assert TEST_REDIS_DATABASE != "0"
    assert choose_redis_url(env, {}) == f"redis://localhost:6381/{TEST_REDIS_DATABASE}"
    assert (
        choose_redis_url({}, {"REDIS_URL": "redis://:p@h:1"})
        == f"redis://:p@h:1/{TEST_REDIS_DATABASE}"
    )
    assert choose_redis_url({}, {}) is None


def test_the_database_of_the_app_is_never_chosen_from_dotenv() -> None:
    """It holds data to keep, also when its name says it is for tests."""
    assert choose_database_url({}, {"DATABASE_URL": TEST}) is None


@pytest.mark.parametrize(
    "chosen",
    [
        TEST,
        TEST.replace("u:p@localhost", "other:q@127.0.0.1"),
        TEST.replace("+asyncpg", ""),
        TEST + "?ssl=disable",
    ],
)
def test_the_database_of_the_app_is_refused_however_it_is_named(chosen: str) -> None:
    with pytest.raises(UnsafeTestDatabaseError):
        keep_off_the_app_database(chosen, {"DATABASE_URL": TEST})


def test_other_databases_may_be_emptied() -> None:
    other = TEST.replace("treking_site_test_db", "chautari_test")
    for app in ({"DATABASE_URL": TEST}, {"DATABASE_URL": ""}, {}):
        assert keep_off_the_app_database(other, app) == other
        assert keep_off_the_app_database(None, app) is None


@pytest.mark.parametrize("host", ["localhost:5433", "192.168.1.20:5433", "db"])
def test_the_reference_database_is_refused_without_a_dotenv(host: str) -> None:
    """A second checkout has no `.env` to compare with."""
    with pytest.raises(UnsafeTestDatabaseError):
        keep_off_the_app_database(TEST.replace("localhost:5433", host), {})
