"""Queries on the media tables."""

from collections.abc import Collection
from typing import Any
from uuid import UUID

from sqlalchemy import delete, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import has_words
from app.modules.media.models import Media, MediaUse
from app.modules.media.schemas import MediaFilters


class MediaRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def by_id(self, media_id: UUID) -> Media | None:
        return await self.session.get(Media, media_id)

    async def locked(self, media_id: UUID) -> Media | None:
        return await self.session.get(Media, media_id, with_for_update=True, populate_existing=True)

    async def by_upload(self, sha256: str) -> Media | None:
        return await self.session.scalar(select(Media).where(Media.upload_sha256 == sha256))

    async def insert_if_new(self, values: dict[str, Any]) -> Media | None:
        """None when the same file was stored in the meantime."""
        return await self.session.scalar(
            insert(Media)
            .values(**values)
            .on_conflict_do_nothing(index_elements=[Media.upload_sha256])
            .returning(Media)
        )

    async def delete(self, media: Media) -> None:
        await self.session.execute(delete(Media).where(Media.id == media.id))

    async def page(self, filters: MediaFilters) -> tuple[list[Media], int]:
        conditions = []
        if filters.q is not None:
            conditions.append(has_words(filters.q, Media.filename, Media.default_alt))
        if filters.unused:
            conditions.append(~exists().where(MediaUse.media_id == Media.id))
        total = await self.session.scalar(
            select(func.count()).select_from(Media).where(*conditions)
        )
        if not total or filters.offset >= total:
            return [], total or 0
        order = (
            (func.lower(Media.filename), Media.id)
            if filters.sort == "filename"
            else (Media.created_at.desc(), Media.id.desc())
        )
        rows = await self.session.scalars(
            select(Media)
            .where(*conditions)
            .order_by(*order)
            .limit(filters.page_size)
            .offset(filters.offset)
        )
        return list(rows), total

    async def by_ids(self, ids: Collection[UUID]) -> list[Media]:
        if not ids:
            return []
        return list(await self.session.scalars(select(Media).where(Media.id.in_(ids))))

    async def hold(self, ids: Collection[UUID]) -> set[UUID]:
        """The images that exist, kept from being deleted until the transaction ends."""
        if not ids:
            return set()
        rows = await self.session.scalars(
            select(Media.id)
            .where(Media.id.in_(ids))
            .order_by(Media.id)
            .with_for_update(read=True, key_share=True)
        )
        return set(rows)

    async def uses_of(self, ids: Collection[UUID]) -> list[MediaUse]:
        if not ids:
            return []
        rows = await self.session.scalars(
            select(MediaUse)
            .where(MediaUse.media_id.in_(ids))
            .order_by(MediaUse.entity_type, MediaUse.title, MediaUse.entity_id)
        )
        return list(rows)

    async def replace_uses(
        self, entity_type: str, entity_id: str, title: str, ids: Collection[UUID]
    ) -> None:
        await self.session.execute(
            delete(MediaUse).where(
                MediaUse.entity_type == entity_type, MediaUse.entity_id == entity_id
            )
        )
        if ids:
            entity = {"entity_type": entity_type, "entity_id": entity_id, "title": title}
            await self.session.execute(
                insert(MediaUse), [entity | {"media_id": media_id} for media_id in sorted(ids)]
            )
