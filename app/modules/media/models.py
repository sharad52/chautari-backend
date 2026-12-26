"""Images and where they are used (MU-05, MU-07, MU-08)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import new_id


class Media(Base):
    __tablename__ = "media"
    __table_args__ = (
        CheckConstraint(
            "mime_type IN ('image/jpeg', 'image/png', 'image/webp', 'image/avif')",
            name="mime_type_known",
        ),
        CheckConstraint("bytes BETWEEN 1 AND 10485760", name="bytes_in_range"),
        CheckConstraint(
            "width BETWEEN 1 AND 8000 AND height BETWEEN 1 AND 8000", name="size_in_range"
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index("ix_media_created_at", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    # Random, so an address cannot be guessed; the uploaded name is only shown.
    storage_key: Mapped[str] = mapped_column(String(100), unique=True)
    upload_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    filename: Mapped[str] = mapped_column(String(120))
    mime_type: Mapped[str] = mapped_column(String(20))
    bytes: Mapped[int] = mapped_column(Integer)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    blur_data_url: Mapped[str | None] = mapped_column(Text)
    default_alt: Mapped[str] = mapped_column(String(200), default="")
    credit: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="RESTRICT")
    )
    version: Mapped[int] = mapped_column(Integer, default=1)


class MediaUse(Base):
    """One item that shows an image. The foreign key refuses deleting a used image."""

    __tablename__ = "media_uses"
    __table_args__ = (Index("ix_media_uses_entity", "entity_type", "entity_id"),)

    media_id: Mapped[UUID] = mapped_column(
        ForeignKey("media.id", ondelete="RESTRICT"), primary_key=True
    )
    entity_type: Mapped[str] = mapped_column(String(40), primary_key=True)
    entity_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
