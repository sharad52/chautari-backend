"""Queries every content table needs."""

from collections.abc import Collection, Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Select, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.core.content import ContentColumns
from app.modules.content.models import OldSlug

# Any number no other advisory lock uses.
_CONTENT_CHANGES = 20_261_226


def had_slug(entity: str, slug: str) -> Select[UUID]:
    """The id of the item that had this address before."""
    return select(OldSlug.entity_id).where(OldSlug.entity_type == entity, OldSlug.slug == slug)


class ContentRepository[Model: ContentColumns]:
    def __init__(self, session: AsyncSession, model: type[Model]) -> None:
        self.session = session
        self.model = model

    async def take_turn(self) -> None:
        """One change to content at a time, until the transaction ends. Changing an address
        needs a stronger lock on the item than those who point at it leave room for: two
        saves would each wait for the other, and the database would end one of them."""
        await self.session.execute(select(func.pg_advisory_xact_lock(_CONTENT_CHANGES)))

    async def by_id(self, item_id: UUID) -> Model | None:
        return await self.session.get(self.model, item_id)

    async def locked(self, item_id: UUID) -> Model | None:
        """Kept from being changed by others until the transaction ends. Other items may
        still point at it meanwhile."""
        return await self.session.get(
            self.model, item_id, with_for_update={"key_share": True}, populate_existing=True
        )

    async def locked_all(self, ids: Collection[UUID]) -> dict[UUID, Model]:
        """Those that exist, each locked as by `locked`."""
        rows = await self.session.scalars(
            select(self.model)
            .where(self.model.id.in_(ids))
            .order_by(self.model.id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
        return {item.id: item for item in rows}

    async def published(self, ids: Collection[UUID]) -> set[UUID]:
        """The ones among `ids` that visitors can see."""
        query = select(self.model.id).where(
            self.model.id.in_(ids), self.model.status == "published"
        )
        return set(await self.session.scalars(query))

    async def statuses(
        self, model: type[ContentColumns], ids: Collection[UUID], *, hold: bool
    ) -> dict[UUID, str]:
        """The status of the items that exist. With `hold` it cannot change before this
        transaction ends; otherwise only deleting them waits."""
        if not ids:
            return {}
        rows = await self.session.execute(
            select(model.id, model.status)
            .where(model.id.in_(ids))
            .order_by(model.id)
            .with_for_update(read=True, key_share=not hold)
        )
        return {row.id: row.status for row in rows}

    async def slug_taken(self, slug: str, by_other_than: UUID) -> bool:
        column: InstrumentedAttribute[str] = self.model.slug  # type: ignore[attr-defined]
        query = select(self.model.id).where(column == slug, self.model.id != by_other_than)
        return await self.session.scalar(query) is not None

    async def save(self, item: Model) -> None:
        self.session.add(item)
        await self.session.flush()

    async def delete(self, item: Model) -> None:
        await self.session.execute(delete(self.model).where(self.model.id == item.id))

    async def page(
        self,
        conditions: Sequence[ColumnElement[bool]],
        order: Sequence[ColumnElement[Any]],
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[Model], int]:
        query = select(func.count()).select_from(self.model).where(*conditions)
        total = await self.session.scalar(query) or 0
        if offset >= total:
            return [], total
        rows = await self.session.scalars(
            select(self.model)
            .where(*conditions)
            .order_by(*order, self.model.id)
            .limit(limit)
            .offset(offset)
        )
        return list(rows), total

    async def newest_drafts(self, limit: int) -> list[Model]:
        rows = await self.session.scalars(
            select(self.model)
            .where(self.model.status == "draft")
            .order_by(self.model.updated_at.desc(), self.model.id.desc())
            .limit(limit)
        )
        return list(rows)

    async def exists(self, *conditions: ColumnElement[bool]) -> bool:
        return bool(await self.session.scalar(select(select(1).where(*conditions).exists())))

    # ---- addresses that were used before

    async def free_old_slug(self, entity: str, slug: str) -> None:
        """Visitors find an item at this address now: it no longer leads to another one."""
        await self.session.execute(
            delete(OldSlug).where(OldSlug.entity_type == entity, OldSlug.slug == slug)
        )

    async def remember_slug(self, entity: str, slug: str, item_id: UUID) -> None:
        """An address that still leads to another item stays with that one: visitors
        never found this item there, or it would have been freed."""
        statement = insert(OldSlug).values(entity_type=entity, slug=slug, entity_id=item_id)
        await self.session.execute(
            statement.on_conflict_do_nothing(index_elements=[OldSlug.entity_type, OldSlug.slug])
        )

    async def forget_slugs(self, entity: str, item_id: UUID) -> None:
        await self.session.execute(
            delete(OldSlug).where(OldSlug.entity_type == entity, OldSlug.entity_id == item_id)
        )

    # ---- ordered links to other items

    async def linked(
        self,
        owner: InstrumentedAttribute[UUID],
        target: InstrumentedAttribute[UUID],
        position: InstrumentedAttribute[int],
        ids: Collection[UUID],
    ) -> dict[UUID, list[UUID]]:
        """Per owner in `ids`, the targets in their order."""
        links: dict[UUID, list[UUID]] = {item_id: [] for item_id in ids}
        if ids:
            rows = await self.session.execute(
                select(owner, target).where(owner.in_(ids)).order_by(owner, position)
            )
            for owner_id, target_id in rows:
                links[owner_id].append(target_id)
        return links

    async def replace_links(
        self, owner: InstrumentedAttribute[UUID], item_id: UUID, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        table = owner.class_
        await self.session.execute(delete(table).where(owner == item_id))
        if rows:
            await self.session.execute(insert(table), [dict(row) for row in rows])
