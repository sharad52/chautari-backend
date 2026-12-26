"""Pages, FAQs and testimonials."""

from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.content import ContentColumns, content_checks
from app.core.db import Base


class Page(ContentColumns, Base):
    __tablename__ = "pages"
    __table_args__ = content_checks()

    slug: Mapped[str] = mapped_column(String(80), unique=True)
    title: Mapped[str] = mapped_column(String(120))
    summary: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    seo: Mapped[dict[str, Any]] = mapped_column(JSONB)


class Faq(ContentColumns, Base):
    __tablename__ = "faqs"
    __table_args__ = (
        *content_checks(),
        CheckConstraint(
            "CASE scope_type"
            " WHEN 'general' THEN destination_id IS NULL AND package_id IS NULL"
            " WHEN 'destination' THEN destination_id IS NOT NULL AND package_id IS NULL"
            " WHEN 'package' THEN destination_id IS NULL AND package_id IS NOT NULL"
            " ELSE false END",
            name="scope_has_its_place",
        ),
        CheckConstraint(
            "category IN ('booking', 'payment', 'trekking', 'safety', 'other')",
            name="category_known",
        ),
        CheckConstraint("position BETWEEN 0 AND 999", name="position_in_range"),
    )

    question: Mapped[str] = mapped_column(String(200))
    answer: Mapped[str] = mapped_column(Text)
    scope_type: Mapped[str] = mapped_column(String(20))
    destination_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("destinations.id", ondelete="RESTRICT"), index=True
    )
    package_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("packages.id", ondelete="RESTRICT"), index=True
    )
    category: Mapped[str] = mapped_column(String(20))
    position: Mapped[int] = mapped_column(Integer)

    @property
    def scope(self) -> dict[str, Any]:
        """As the contract has it."""
        places = {"destinationId": self.destination_id, "packageId": self.package_id}
        return {"type": self.scope_type} | {k: v for k, v in places.items() if v is not None}


class Testimonial(ContentColumns, Base):
    __tablename__ = "testimonials"
    __table_args__ = (
        *content_checks(),
        CheckConstraint("rating BETWEEN 1 AND 5", name="rating_in_range"),
        CheckConstraint("trip_month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'", name="trip_month_valid"),
        CheckConstraint("status <> 'published' OR consent IS NOT NULL", name="consent_given"),
    )

    author_name: Mapped[str] = mapped_column(String(60))
    author_country: Mapped[str] = mapped_column(String(2))
    quote: Mapped[str] = mapped_column(Text)
    rating: Mapped[int | None] = mapped_column(Integer)
    # YYYY-MM, which also sorts as text.
    trip_month: Mapped[str] = mapped_column(String(7))
    destination_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("destinations.id", ondelete="RESTRICT"), index=True
    )
    package_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("packages.id", ondelete="RESTRICT"), index=True
    )
    photo: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    consent: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
