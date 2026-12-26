"""Catalogue queries beyond what every content table has."""

from collections import defaultdict
from collections.abc import Collection
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.models import Package, Route
from app.modules.catalog.prices import Price


class RouteFacts(NamedTuple):
    destination_id: UUID
    days: int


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

    async def published_prices(self, destination_ids: Collection[UUID]) -> dict[UUID, list[Price]]:
        rows = await self.session.execute(
            select(Package.destination_id, Package.price_amount, Package.price_currency).where(
                Package.destination_id.in_(destination_ids), Package.status == "published"
            )
        )
        prices: dict[UUID, list[Price]] = defaultdict(list)
        for destination_id, amount, currency in rows:
            prices[destination_id].append(Price(amount, currency))
        return prices

    async def package_counts(self, destination_ids: Collection[UUID]) -> dict[UUID, int]:
        rows = await self.session.execute(
            select(Package.destination_id, func.count())
            .where(Package.destination_id.in_(destination_ids))
            .group_by(Package.destination_id)
        )
        return {row[0]: row[1] for row in rows}
