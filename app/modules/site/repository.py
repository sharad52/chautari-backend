"""Queries on settings, regions and homepage sections."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.site.models import HomepageSection, Region, SiteSettings
from app.modules.site.schemas import RegionIn


class SiteRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def settings(self, *, lock: bool = False) -> SiteSettings | None:
        query = select(SiteSettings)
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        return await self.session.scalar(query)

    async def add(self, *items: SiteSettings | HomepageSection) -> None:
        self.session.add_all(items)
        await self.session.flush()

    async def regions(self) -> list[Region]:
        query = select(Region).order_by(Region.position, Region.name, Region.id)
        return list(await self.session.scalars(query))

    async def hold_region(self, region_id: UUID) -> bool:
        """Whether it exists; if so it cannot be removed before the transaction ends."""
        query = select(Region.id).where(Region.id == region_id)
        found = await self.session.scalar(query.with_for_update(read=True, key_share=True))
        return found is not None

    async def remove_regions_except(self, kept: set[UUID]) -> None:
        """Fails with an IntegrityError while a destination is in one of the others."""
        await self.session.execute(delete(Region).where(Region.id.not_in(kept)))

    async def save_regions(self, regions: Sequence[RegionIn]) -> None:
        statement = insert(Region)
        columns = ("slug", "name", "summary", "position")
        await self.session.execute(
            statement.on_conflict_do_update(
                index_elements=[Region.id],
                set_={name: getattr(statement.excluded, name) for name in columns},
            ),
            [region.model_dump() for region in regions],
        )

    async def section(self, section_type: str) -> HomepageSection | None:
        """Locked, to be changed."""
        return await self.session.get(
            HomepageSection, section_type, with_for_update=True, populate_existing=True
        )

    async def sections(self) -> list[HomepageSection]:
        query = select(HomepageSection).order_by(HomepageSection.position)
        return list(await self.session.scalars(query))

    async def lock_sections(self) -> list[HomepageSection]:
        """All of them, locked in a fixed order so that two changes cannot deadlock."""
        rows = await self.session.scalars(
            select(HomepageSection)
            .order_by(HomepageSection.type)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return sorted(rows, key=lambda section: section.position)
