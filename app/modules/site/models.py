"""One row of settings, the regions, and the nine homepage sections."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class SiteSettings(Base):
    __tablename__ = "site_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="only_one"),
        CheckConstraint("version >= 1", name="version_positive"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False, default=1)
    # Checked by `SiteSettingsFields` before it is stored; the regions have their own table.
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="RESTRICT")
    )


class Region(Base):
    __tablename__ = "regions"
    __table_args__ = (
        CheckConstraint("position BETWEEN 0 AND 999", name="position_in_range"),
        # Checked at commit, so two regions can trade slugs.
        UniqueConstraint("slug", deferrable=True, initially="DEFERRED"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(60))
    summary: Mapped[str] = mapped_column(String(300))
    position: Mapped[int] = mapped_column(Integer)


class HomepageSection(Base):
    __tablename__ = "homepage_sections"
    __table_args__ = (
        CheckConstraint(
            "type IN ('hero', 'nextDepartures', 'valueProps', 'popularDestinations', 'regions', "
            "'howItWorks', 'guidesCta', 'testimonials', 'faq')",
            name="type_known",
        ),
        CheckConstraint("position BETWEEN 0 AND 20", name="position_in_range"),
        CheckConstraint(
            "(type = 'hero') = (position = 0) AND (type <> 'hero' OR visible)",
            name="hero_first_and_visible",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        UniqueConstraint("position", deferrable=True, initially="DEFERRED"),
    )

    type: Mapped[str] = mapped_column(String(20), primary_key=True)
    position: Mapped[int] = mapped_column(Integer)
    visible: Mapped[bool] = mapped_column(Boolean)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="RESTRICT")
    )
