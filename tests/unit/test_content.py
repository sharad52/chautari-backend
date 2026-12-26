"""Status, version and audit rules every content type shares (CI-03, CI-09, AU-02)."""

from datetime import timedelta

import pytest
from sqlalchemy import String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.content import (
    ContentColumns,
    StatusAction,
    change_status,
    check_version,
    new_content,
    touch,
)
from app.core.errors import ConflictError, ErrorCode
from app.core.ids import new_id
from app.modules.audit.service import changes_between
from tests.helpers import FakeClock


class OwnBase(DeclarativeBase):
    """Not the app's Base: this table must never reach the database."""


class Item(ContentColumns, OwnBase):
    __tablename__ = "items"
    name: Mapped[str] = mapped_column(String(80))


MAYA, RAM = new_id(), new_id()


def test_new_content_is_a_draft() -> None:
    clock = FakeClock()
    item = Item(name="x", **new_content(clock.now(), MAYA))
    assert (item.status, item.version, item.published_at) == ("draft", 1, None)
    assert (item.created_by, item.updated_by, item.created_at) == (MAYA, MAYA, clock.now())


@pytest.mark.parametrize(
    ("status", "action", "after"),
    [
        ("draft", "publish", "published"),
        ("draft", "unpublish", None),
        ("draft", "archive", "archived"),
        ("published", "publish", None),
        ("published", "unpublish", "draft"),
        ("published", "archive", "archived"),
        ("archived", "publish", "published"),
        ("archived", "unpublish", None),
        ("archived", "archive", None),
    ],
)
def test_status_changes(status: str, action: StatusAction, after: str | None) -> None:
    clock = FakeClock()
    item = Item(name="x", **new_content(clock.now(), MAYA))
    item.status = status
    later = clock.now() + timedelta(hours=1)
    if after is None:
        with pytest.raises(ConflictError) as caught:
            change_status(item, action, later, RAM)
        assert caught.value.error_code is ErrorCode.INVALID_STATE
        assert (item.status, item.version) == (status, 1)
        return
    change_status(item, action, later, RAM)
    assert (item.status, item.version, item.updated_by) == (after, 2, RAM)
    assert item.published_at == (later if action == "publish" else None)


def test_a_stale_version_is_a_conflict_that_shows_the_stored_item() -> None:
    item = Item(name="x", **new_content(FakeClock().now(), MAYA))
    touch(item, FakeClock().now(), RAM)
    check_version(item, 2, lambda: {"name": "x"})
    for stale in (1, 3):
        with pytest.raises(ConflictError) as caught:
            check_version(item, stale, lambda: {"name": "x"})
        assert caught.value.error_code is ErrorCode.VERSION_CONFLICT
        assert caught.value.current == {"name": "x"}


def test_changes_between_lists_only_what_changed_and_cuts_long_text() -> None:
    before = {"name": "A", "days": [1], "text": "x" * 600, "same": 1, "version": 1}
    after = {
        "name": "B",
        "days": [1],
        "text": "y" * 600,
        "same": 1,
        "version": 2,
        "new": {"note": "z" * 600},
    }
    changes = {change.path: change for change in changes_between(before, after)}
    assert set(changes) == {"name", "text", "new"}
    assert (changes["name"].old, changes["name"].new) == ("A", "B")
    assert changes["text"].new == "y" * 500 + "…"
    assert changes["new"].old is None
    assert changes["new"].new == {"note": "z" * 500 + "…"}
