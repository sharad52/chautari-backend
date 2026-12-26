"""The catalogue tables. Lists and texts that are only ever read whole are JSON, checked by
the request schemas; what other rows point at or lists filter by has its own column."""

from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.content import ContentColumns, content_checks
from app.core.db import Base


class Route(ContentColumns, Base):
    __tablename__ = "routes"
    __table_args__ = (
        *content_checks(),
        # What the foreign keys of destinations and packages point at: a route together
        # with the destination it belongs to.
        UniqueConstraint("id", "destination_id", name="uq_routes_id_destination_id"),
        CheckConstraint("jsonb_array_length(days) BETWEEN 1 AND 60", name="days_in_range"),
        CheckConstraint("distance_km BETWEEN 0 AND 500", name="distance_in_range"),
    )

    slug: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    destination_id: Mapped[UUID] = mapped_column(
        ForeignKey("destinations.id", ondelete="RESTRICT"), index=True
    )
    summary: Mapped[str] = mapped_column(String(300))
    distance_km: Mapped[float | None] = mapped_column(Double)
    days: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)


class Destination(ContentColumns, Base):
    __tablename__ = "destinations"
    __table_args__ = (
        *content_checks(),
        # The reference route is one of this destination's own.
        ForeignKeyConstraint(
            ["reference_route_id", "id"],
            ["routes.id", "routes.destination_id"],
            name="fk_destinations_reference_route_id_routes",
            ondelete="RESTRICT",
            use_alter=True,
        ),
        CheckConstraint(
            "typical_days_min BETWEEN 1 AND typical_days_max AND typical_days_max <= 60",
            name="typical_days_in_range",
        ),
        CheckConstraint("max_altitude_m BETWEEN 0 AND 8849", name="altitude_in_range"),
        CheckConstraint("popularity BETWEEN 0 AND 1000", name="popularity_in_range"),
        CheckConstraint(
            "difficulty IN ('easy', 'moderate', 'challenging', 'strenuous')",
            name="difficulty_known",
        ),
    )

    slug: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    region_id: Mapped[UUID] = mapped_column(
        ForeignKey("regions.id", ondelete="RESTRICT"), index=True
    )
    summary: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text)
    difficulty: Mapped[str] = mapped_column(String(20))
    typical_days_min: Mapped[int] = mapped_column(Integer)
    typical_days_max: Mapped[int] = mapped_column(Integer)
    max_altitude_m: Mapped[int] = mapped_column(Integer)
    best_seasons: Mapped[list[str]] = mapped_column(JSONB)
    permits: Mapped[list[str]] = mapped_column(JSONB)
    start_point: Mapped[str] = mapped_column(String(80))
    end_point: Mapped[str] = mapped_column(String(80))
    reference_route_id: Mapped[UUID | None] = mapped_column(index=True)
    cover_image: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    gallery: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    popularity: Mapped[int] = mapped_column(Integer)
    seo: Mapped[dict[str, Any]] = mapped_column(JSONB)

    @property
    def typical_days(self) -> dict[str, int]:
        return {"min": self.typical_days_min, "max": self.typical_days_max}
