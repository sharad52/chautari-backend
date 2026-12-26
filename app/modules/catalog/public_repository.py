"""What visitors can see of the catalogue. Every query here asks for published items, and
for a package also that its destination and route are published (AC-05)."""

from collections import defaultdict
from collections.abc import Collection, Sequence
from datetime import date, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import ColumnElement, Select, String, case, cast, exists, func, or_, select
from sqlalchemy.dialects.postgresql import JSONPATH, distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.text import folded
from app.modules.catalog.models import (
    Departure,
    Destination,
    Guide,
    GuideDestination,
    Package,
    PackageGuide,
    Route,
)
from app.modules.catalog.repository import from_prices
from app.modules.catalog.schemas import (
    PublicDestinationQuery,
    PublicGuideQuery,
    PublicPackageQuery,
)
from app.modules.content.repository import had_slug

type Entity = Literal["destination", "guide", "package"]

_LIVE: dict[Entity, Select[Any]] = {
    "destination": select(Destination).where(Destination.status == "published"),
    "guide": select(Guide).where(Guide.status == "published"),
    "package": select(Package)
    .join(Destination, Package.destination_id == Destination.id)
    .join(Route, Package.route_id == Route.id)
    .where(
        Package.status == "published",
        Destination.status == "published",
        Route.status == "published",
    ),
}
_MODEL: dict[Entity, Any] = {"destination": Destination, "guide": Guide, "package": Package}

# Both booked and held seats are taken.
_SEATS_LEFT = Departure.seats_total - Departure.seats_booked - Departure.seats_held
# Prices are at most this; it also keeps a huge budget inside the column's type.
_HIGHEST_PRICE = 100_000_000


# How long a package page still shows a date that has left.
DEPARTED = timedelta(days=30)


class PublicCatalogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _page(
        self, query: Select[Any], order: Sequence[Any], *, limit: int, offset: int
    ) -> tuple[list[Any], int]:
        count = select(func.count()).select_from(query.subquery())
        total = await self.session.scalar(count) or 0
        if offset >= total:
            return [], total
        rows = await self.session.scalars(query.order_by(*order).limit(limit).offset(offset))
        return list(rows), total

    async def by_slug(self, entity: Entity, slug: str) -> Any | None:
        """Also by an address the item had before."""
        model = _MODEL[entity]
        found = or_(model.slug == slug, model.id.in_(had_slug(entity, slug)))
        return await self.session.scalar(_LIVE[entity].where(found))

    # ---- destinations

    async def destinations(
        self,
        query: PublicDestinationQuery,
        region_id: UUID | None,
        words: Sequence[tuple[str, Collection[UUID]]],
    ) -> tuple[list[Destination], int]:
        """`words`: each word of the search, with the regions whose name has it."""
        price = from_prices().subquery()
        found = (
            _LIVE["destination"]
            .outerjoin(Route, Destination.reference_route_id == Route.id)
            .outerjoin(price, price.c.destination_id == Destination.id)
        )
        if query.region is not None:
            found = found.where(Destination.region_id == region_id)
        if query.difficulty is not None:
            found = found.where(Destination.difficulty == query.difficulty)
        if query.min_days is not None:
            found = found.where(Destination.typical_days_max >= query.min_days)
        if query.max_days is not None:
            found = found.where(Destination.typical_days_min <= query.max_days)
        if query.budget_max is not None:
            affordable = (
                _LIVE["package"]
                .with_only_columns(Package.destination_id)
                .where(
                    Package.price_currency == query.currency,
                    Package.price_amount <= min(query.budget_max, _HIGHEST_PRICE),
                )
                .correlate(None)
            )
            found = found.where(Destination.id.in_(affordable))
        stops = cast(func.jsonb_path_query_array(Route.days, cast("$[*].to", JSONPATH)), String)
        searched = folded(
            Destination.name,
            Destination.summary,
            Destination.start_point,
            Destination.end_point,
            case((Route.status == "published", stops), else_=None),
        )
        for word, regions in words:
            found = found.where(
                or_(searched.contains(word, autoescape=True), Destination.region_id.in_(regions))
            )
        order = {
            "popular": (Destination.popularity.desc(),),
            "name": (),
            "price-asc": (price.c.currency.asc().nulls_last(), price.c.amount.asc()),
            "price-desc": (price.c.currency.asc().nulls_last(), price.c.amount.desc()),
            "days-asc": (Destination.typical_days_min.asc(), Destination.typical_days_max.asc()),
            "days-desc": (Destination.typical_days_max.desc(), Destination.typical_days_min.desc()),
        }[query.sort]
        by_name: tuple[Any, ...] = (func.lower(Destination.name), Destination.id)
        return await self._page(
            found, (*order, *by_name), limit=query.page_size, offset=query.offset
        )

    async def destinations_of_guide(self, guide_id: UUID) -> list[Destination]:
        rows = await self.session.scalars(
            _LIVE["destination"]
            .join(GuideDestination, GuideDestination.destination_id == Destination.id)
            .where(GuideDestination.guide_id == guide_id)
            .order_by(func.lower(Destination.name), Destination.id)
        )
        return list(rows)

    async def destination(self, destination_id: UUID) -> Destination | None:
        found = _LIVE["destination"].where(Destination.id == destination_id)
        destination: Destination | None = await self.session.scalar(found)
        return destination

    async def destination_slugs(self, ids: Collection[UUID]) -> dict[UUID, str]:
        rows = await self.session.execute(
            select(Destination.id, Destination.slug).where(
                Destination.id.in_(ids), Destination.status == "published"
            )
        )
        return {row[0]: row[1] for row in rows}

    async def route_days(self, route_ids: Collection[UUID]) -> dict[UUID, list[dict[str, Any]]]:
        rows = await self.session.execute(
            select(Route.id, Route.days).where(Route.id.in_(route_ids), Route.status == "published")
        )
        return {row[0]: row[1] for row in rows}

    # ---- guides

    async def guides(
        self, query: PublicGuideQuery, words: Sequence[str]
    ) -> tuple[list[Guide], int]:
        found = _LIVE["guide"]
        if query.destination is not None:
            found = found.where(
                exists().where(
                    GuideDestination.guide_id == Guide.id,
                    GuideDestination.destination_id == Destination.id,
                    Destination.slug == query.destination,
                    Destination.status == "published",
                )
            )
        if query.language is not None:
            found = found.where(Guide.languages.contains([query.language]))
        for word in words:
            found = found.where(folded(Guide.name, Guide.bio).contains(word, autoescape=True))
        order = [Guide.years_experience.desc()] if query.sort == "-yearsExperience" else []
        return await self._page(
            found,
            [*order, func.lower(Guide.name), Guide.id],
            limit=query.page_size,
            offset=query.offset,
        )

    async def guides_at(self, destination_id: UUID, package_ids: Collection[UUID]) -> list[Guide]:
        """Those who work there and those on its packages."""
        works_there = select(GuideDestination.guide_id).where(
            GuideDestination.destination_id == destination_id
        )
        leads_there = select(PackageGuide.guide_id).where(PackageGuide.package_id.in_(package_ids))
        rows = await self.session.scalars(
            _LIVE["guide"]
            .where(or_(Guide.id.in_(works_there), Guide.id.in_(leads_there)))
            .order_by(func.lower(Guide.name), Guide.id)
        )
        return list(rows)

    async def guides_of_packages(self, package_ids: Collection[UUID]) -> dict[UUID, list[Guide]]:
        """In the package's order: the lead guide first."""
        rows = await self.session.execute(
            select(PackageGuide.package_id, Guide)
            .join(Guide, PackageGuide.guide_id == Guide.id)
            .where(PackageGuide.package_id.in_(package_ids), Guide.status == "published")
            .order_by(PackageGuide.package_id, PackageGuide.position)
        )
        guides: dict[UUID, list[Guide]] = defaultdict(list)
        for package_id, guide in rows:
            guides[package_id].append(guide)
        return guides

    async def places_of_guides(self, guide_ids: Collection[UUID]) -> dict[UUID, list[UUID]]:
        rows = await self.session.execute(
            select(GuideDestination.guide_id, GuideDestination.destination_id)
            .join(Destination, GuideDestination.destination_id == Destination.id)
            .where(GuideDestination.guide_id.in_(guide_ids), Destination.status == "published")
            .order_by(GuideDestination.guide_id, GuideDestination.position)
        )
        places: dict[UUID, list[UUID]] = defaultdict(list)
        for guide_id, destination_id in rows:
            places[guide_id].append(destination_id)
        return places

    # ---- packages and their dates

    async def packages(
        self,
        query: PublicPackageQuery,
        region_id: UUID | None,
        words: Sequence[str],
        today: date,
        ended: Collection[UUID],
    ) -> tuple[list[Package], int]:
        soonest = (
            select(Departure.package_id, func.min(Departure.start_date).label("day"))
            .where(*_bookable(today, ended))
            .group_by(Departure.package_id)
            .subquery()
        )
        found = _LIVE["package"].outerjoin(soonest, soonest.c.package_id == Package.id)
        if query.destination is not None:
            found = found.where(Destination.slug == query.destination)
        if query.region is not None:
            found = found.where(Destination.region_id == region_id)
        for word in words:
            searched = folded(Package.title, Destination.name)
            found = found.where(searched.contains(word, autoescape=True))
        next_departure = (soonest.c.day.asc().nulls_last(),)
        order = {
            "next-departure": next_departure,
            "departure": next_departure,
            "price-asc": (Package.price_currency.asc(), Package.price_amount.asc()),
            "price-desc": (Package.price_currency.asc(), Package.price_amount.desc()),
            "days-asc": (Package.duration_days.asc(),),
            "title": (),
        }[query.sort]
        by_title: tuple[Any, ...] = (func.lower(Package.title), Package.id)
        return await self._page(
            found, (*order, *by_title), limit=query.page_size, offset=query.offset
        )

    async def packages_at(self, destination_id: UUID) -> list[Package]:
        rows = await self.session.scalars(
            _LIVE["package"]
            .where(Package.destination_id == destination_id)
            .order_by(Package.duration_days, func.lower(Package.title), Package.id)
        )
        return list(rows)

    async def packages_with(self, guide_id: UUID) -> list[Package]:
        rows = await self.session.scalars(
            _LIVE["package"]
            .join(PackageGuide, PackageGuide.package_id == Package.id)
            .where(PackageGuide.guide_id == guide_id)
            .order_by(func.lower(Package.title), Package.id)
        )
        return list(rows)

    async def departures(self, package_id: UUID, today: date) -> list[Departure]:
        """Also those that left recently: the page shows them as "Departed"."""
        rows = await self.session.scalars(
            select(Departure)
            .where(Departure.package_id == package_id, Departure.start_date >= today - DEPARTED)
            .order_by(Departure.start_date)
        )
        return list(rows)

    async def next_departures(
        self, package_ids: Collection[UUID], today: date, ended: Collection[UUID]
    ) -> dict[UUID, Departure]:
        """The first date of each package that can still be booked."""
        rows = await self.session.scalars(
            select(Departure)
            .where(Departure.package_id.in_(package_ids), *_bookable(today, ended))
            .ext(distinct_on(Departure.package_id))
            .order_by(Departure.package_id, Departure.start_date)
        )
        return {item.package_id: item for item in rows}

    async def addresses(self, entity: Entity) -> list[Any]:
        """`slug` and `updated_at` of everything visitors can see."""
        model = _MODEL[entity]
        rows = await self.session.execute(
            _LIVE[entity].with_only_columns(model.slug, model.updated_at).order_by(model.slug)
        )
        return list(rows)


def _bookable(today: date, ended: Collection[UUID]) -> tuple[ColumnElement[bool], ...]:
    """`ended`: dates with seats whose hold has ended without being released yet."""
    free = or_(_SEATS_LEFT > 0, Departure.id.in_(ended))
    return Departure.status == "open", Departure.start_date >= today, free
