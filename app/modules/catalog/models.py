"""The catalogue tables. Lists and texts that are only ever read whole are JSON, checked by
the request schemas; what other rows point at or lists filter by has its own column."""

from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Date,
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
from app.core.ids import new_id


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


class Guide(ContentColumns, Base):
    __tablename__ = "guides"
    __table_args__ = (
        *content_checks(),
        CheckConstraint("years_experience BETWEEN 0 AND 60", name="experience_in_range"),
        CheckConstraint(
            "availability IN ('available', 'limited', 'unavailable')", name="availability_known"
        ),
    )

    slug: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    photo: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    bio: Mapped[str] = mapped_column(Text)
    languages: Mapped[list[str]] = mapped_column(JSONB)
    years_experience: Mapped[int] = mapped_column(Integer)
    availability: Mapped[str] = mapped_column(String(20))
    availability_note: Mapped[str] = mapped_column(String(200))
    # For the admin only, never in a public answer (AC-06).
    licence_number: Mapped[str | None] = mapped_column(String(40))
    contact: Mapped[dict[str, Any]] = mapped_column(JSONB)


class GuideDestination(Base):
    __tablename__ = "guide_destinations"

    guide_id: Mapped[UUID] = mapped_column(
        ForeignKey("guides.id", ondelete="CASCADE"), primary_key=True
    )
    destination_id: Mapped[UUID] = mapped_column(
        ForeignKey("destinations.id", ondelete="RESTRICT"), primary_key=True, index=True
    )
    position: Mapped[int] = mapped_column(Integer)


class Package(ContentColumns, Base):
    __tablename__ = "packages"
    __table_args__ = (
        *content_checks(),
        # The route is one of the package's destination.
        ForeignKeyConstraint(
            ["route_id", "destination_id"],
            ["routes.id", "routes.destination_id"],
            name="fk_packages_route_id_routes",
            ondelete="RESTRICT",
        ),
        CheckConstraint("duration_days BETWEEN 1 AND 60", name="duration_in_range"),
        CheckConstraint("price_amount BETWEEN 1 AND 100000000", name="price_in_range"),
        CheckConstraint("price_currency IN ('NPR', 'USD')", name="currency_known"),
        CheckConstraint(
            "group_min BETWEEN 1 AND group_max AND group_max <= 30", name="group_in_range"
        ),
    )

    slug: Mapped[str] = mapped_column(String(80), unique=True)
    title: Mapped[str] = mapped_column(String(120))
    destination_id: Mapped[UUID] = mapped_column(
        ForeignKey("destinations.id", ondelete="RESTRICT"), index=True
    )
    route_id: Mapped[UUID] = mapped_column(index=True)
    duration_days: Mapped[int] = mapped_column(Integer)
    # Minor units: cents or paisa.
    price_amount: Mapped[int] = mapped_column(Integer)
    price_currency: Mapped[str] = mapped_column(String(3))
    group_min: Mapped[int] = mapped_column(Integer)
    group_max: Mapped[int] = mapped_column(Integer)
    included: Mapped[list[str]] = mapped_column(JSONB)
    not_included: Mapped[list[str]] = mapped_column(JSONB)
    cancellation_policy: Mapped[str] = mapped_column(Text)
    cover_image: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    seo: Mapped[dict[str, Any]] = mapped_column(JSONB)

    @property
    def price_per_person(self) -> dict[str, Any]:
        return {"amount": self.price_amount, "currency": self.price_currency}

    @property
    def group_size(self) -> dict[str, int]:
        return {"min": self.group_min, "max": self.group_max}


class PackageGuide(Base):
    __tablename__ = "package_guides"

    package_id: Mapped[UUID] = mapped_column(
        ForeignKey("packages.id", ondelete="CASCADE"), primary_key=True
    )
    guide_id: Mapped[UUID] = mapped_column(
        ForeignKey("guides.id", ondelete="RESTRICT"), primary_key=True, index=True
    )
    # 0 is the lead guide.
    position: Mapped[int] = mapped_column(Integer)


class Departure(Base):
    """A date of a package. Bookings change the seat counts under a row lock."""

    __tablename__ = "departures"
    __table_args__ = (
        UniqueConstraint("package_id", "start_date"),
        CheckConstraint("status IN ('open', 'closed', 'cancelled')", name="status_known"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("seats_total BETWEEN 1 AND 30", name="seats_in_range"),
        CheckConstraint(
            "seats_booked >= 0 AND seats_held >= 0 AND seats_booked + seats_held <= seats_total",
            name="seats_not_oversold",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    package_id: Mapped[UUID] = mapped_column(ForeignKey("packages.id", ondelete="CASCADE"))
    start_date: Mapped[date] = mapped_column(Date)
    seats_total: Mapped[int] = mapped_column(Integer)
    seats_held: Mapped[int] = mapped_column(Integer, default=0)
    seats_booked: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(10))
    version: Mapped[int] = mapped_column(Integer, default=1)

    @property
    def seats_taken(self) -> int:
        return self.seats_booked + self.seats_held

    @property
    def seats_left(self) -> int:
        return self.seats_total - self.seats_taken
