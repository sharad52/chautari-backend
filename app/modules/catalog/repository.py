"""Catalogue queries beyond what every content table has."""

from collections.abc import Collection
from datetime import date
from typing import Any, NamedTuple
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.models import Departure, Destination, Package, Route


class RouteFacts(NamedTuple):
    destination_id: UUID
    days: int


def from_prices() -> Select[UUID, str, int]:
    """The "from" price of each destination, as src/lib/money.ts picks it: the cheapest in
    the currency most of its packages use. Nothing is ever converted. NPR wins a tie, and
    comes first in the alphabet as well."""
    currency = Package.price_currency.label("currency")
    return (
        select(Package.destination_id, currency, func.min(Package.price_amount).label("amount"))
        .join(Route, Package.route_id == Route.id)
        .where(Package.status == "published", Route.status == "published")
        .group_by(Package.destination_id, Package.price_currency)
        .ext(distinct_on(Package.destination_id))
        .order_by(Package.destination_id, func.count().desc(), Package.price_currency)
    )


class CatalogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def route_facts(self, route_id: UUID) -> RouteFacts | None:
        """The route can neither be deleted nor move to another destination before the
        transaction ends."""
        row = (
            await self.session.execute(
                select(Route.destination_id, func.jsonb_array_length(Route.days))
                .where(Route.id == route_id)
                .with_for_update(read=True, key_share=True)
            )
        ).one_or_none()
        return None if row is None else RouteFacts(row[0], row[1])

    async def from_prices(self, destination_ids: Collection[UUID]) -> dict[UUID, dict[str, Any]]:
        """Without those that have no package to show a price of."""
        query = from_prices().where(Package.destination_id.in_(destination_ids))
        rows = await self.session.execute(query)
        return {row[0]: {"amount": row[2], "currency": row[1]} for row in rows}

    async def package_counts(self, destination_ids: Collection[UUID]) -> dict[UUID, int]:
        rows = await self.session.execute(
            select(Package.destination_id, func.count())
            .where(Package.destination_id.in_(destination_ids))
            .group_by(Package.destination_id)
        )
        return {row[0]: row[1] for row in rows}

    # ---- departures

    async def group_maximum(self, package_id: UUID) -> int | None:
        """None without such a package; otherwise it stays until the transaction ends."""
        query = select(Package.group_max).where(Package.id == package_id)
        return await self.session.scalar(query.with_for_update(read=True, key_share=True))

    async def departures(self, package_id: UUID) -> list[Departure]:
        query = select(Departure).where(Departure.package_id == package_id)
        return list(await self.session.scalars(query.order_by(Departure.start_date)))

    async def visible_package(self, package_id: UUID) -> Package | None:
        """Published, with everything it depends on."""
        query = (
            select(Package)
            .join(Route, Package.route_id == Route.id)
            .join(Destination, Package.destination_id == Destination.id)
            .where(Package.id == package_id)
            .where(*(table.status == "published" for table in (Package, Route, Destination)))
        )
        return await self.session.scalar(query)

    async def package_by_id(self, package_id: UUID) -> Package:
        return await self.session.get_one(Package, package_id)

    async def page_slugs(self, departure_id: UUID) -> tuple[str, str] | None:
        """The slugs of the package and the destination of a date."""
        query = (
            select(Package.slug, Destination.slug)
            .join(Departure, Departure.package_id == Package.id)
            .join(Destination, Package.destination_id == Destination.id)
            .where(Departure.id == departure_id)
        )
        found = (await self.session.execute(query)).one_or_none()
        return (found[0], found[1]) if found else None

    async def departure(self, departure_id: UUID) -> Departure | None:
        return await self.session.get(Departure, departure_id)

    async def locked_departure(self, departure_id: UUID) -> Departure | None:
        return await self.session.get(
            Departure, departure_id, with_for_update=True, populate_existing=True
        )

    async def save_departure(self, item: Departure) -> None:
        self.session.add(item)
        await self.session.flush()

    async def delete_departure(self, item: Departure) -> None:
        await self.session.delete(item)
        await self.session.flush()

    async def next_open_dates(self, package_ids: Collection[UUID], today: date) -> dict[UUID, date]:
        rows = await self.session.execute(
            select(Departure.package_id, func.min(Departure.start_date))
            .where(
                Departure.package_id.in_(package_ids),
                Departure.status == "open",
                Departure.start_date > today,
            )
            .group_by(Departure.package_id)
        )
        return {row[0]: row[1] for row in rows}
