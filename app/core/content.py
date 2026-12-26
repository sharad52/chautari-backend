"""What every content type shares: status, version and who changed it (CI-03, CI-09)."""

from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from app.core.errors import ConflictError, ErrorCode
from app.core.ids import new_id
from app.core.schemas import ResponseModel

ContentStatus = Literal["draft", "published", "archived"]
StatusAction = Literal["publish", "unpublish", "archive"]

# The same moves the frontend offers: action -> (allowed from, new status).
_MOVES = {
    "publish": ({"draft", "archived"}, "published"),
    "unpublish": ({"published"}, "draft"),
    "archive": ({"draft", "published"}, "archived"),
}


class ContentColumns:
    """Mixin for content tables. Add `*content_checks()` to the table's constraints."""

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    status: Mapped[str] = mapped_column(String(10), default="draft")
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Set when published and kept afterwards: such an item can no longer be deleted.
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @declared_attr
    def created_by(cls) -> Mapped[UUID | None]:  # noqa: N805
        return mapped_column(ForeignKey("admin_users.id", ondelete="RESTRICT"))

    @declared_attr
    def updated_by(cls) -> Mapped[UUID | None]:  # noqa: N805
        return mapped_column(ForeignKey("admin_users.id", ondelete="RESTRICT"))


def content_checks() -> tuple[CheckConstraint, ...]:
    return (
        CheckConstraint("status IN ('draft', 'published', 'archived')", name="status_known"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "status <> 'published' OR published_at IS NOT NULL", name="published_has_a_date"
        ),
    )


class AdminMetaOut(ResponseModel):
    id: UUID
    status: ContentStatus
    version: int
    created_at: datetime
    updated_at: datetime
    published_at: datetime | None
    created_by: UUID | None
    updated_by: UUID | None


def new_content(now: datetime, admin_id: UUID | None) -> dict[str, Any]:
    """The shared columns of a new draft."""
    return {
        "id": new_id(),
        "status": "draft",
        "version": 1,
        "created_at": now,
        "updated_at": now,
        "published_at": None,
        "created_by": admin_id,
        "updated_by": admin_id,
    }


def touch(item: ContentColumns, now: datetime, admin_id: UUID | None) -> None:
    item.version += 1
    item.updated_at = now
    item.updated_by = admin_id


def check_version(item: Any, version: int, current: Callable[[], Any]) -> None:
    """409 with the stored record when the admin edited an older one. Lock the row first."""
    if item.version != version:
        raise ConflictError(code=ErrorCode.VERSION_CONFLICT, current=current())


def change_status(
    item: ContentColumns, action: StatusAction, now: datetime, admin_id: UUID | None
) -> None:
    allowed_from, status = _MOVES[action]
    if item.status not in allowed_from:
        raise ConflictError(code=ErrorCode.INVALID_STATE)
    if action == "publish":
        item.published_at = now
    item.status = status
    touch(item, now, admin_id)
