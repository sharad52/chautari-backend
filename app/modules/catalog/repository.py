"""Catalogue queries beyond what every content table has."""

from typing import NamedTuple
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.models import Route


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
