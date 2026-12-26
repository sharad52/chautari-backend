"""Addresses that published items had before."""

from uuid import UUID

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class OldSlug(Base):
    __tablename__ = "old_slugs"

    entity_type: Mapped[str] = mapped_column(String(20), primary_key=True)
    slug: Mapped[str] = mapped_column(String(80), primary_key=True)
    # Of different tables, so without a foreign key; removed together with the item.
    entity_id: Mapped[UUID] = mapped_column(index=True)
