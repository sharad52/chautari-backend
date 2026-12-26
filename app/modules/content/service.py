"""Saving, publishing, deleting and listing content (CI-01, CI-03, CI-07, CI-09).

A content type subclasses `ContentService` and says what is its own: how an item is
shown, what it points at, which images it uses. Each public method is one transaction.

Changes to content take turns (`ContentRepository.take_turn`), so that two of them never
wait for each other. The row locks are for everyone else who relies on an item.
"""

from abc import ABC, abstractmethod
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar, cast
from uuid import UUID

from sqlalchemy import ColumnElement
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.content import (
    AdminMetaOut,
    ContentColumns,
    StatusAction,
    change_status,
    check_version,
    new_content,
    touch,
)
from app.core.errors import (
    ConflictError,
    ErrorCode,
    FieldError,
    NotFoundError,
    ValidationFailedError,
)
from app.core.pagination import has_words, ordering
from app.core.schemas import RequestModel
from app.core.services import Services
from app.modules.admins.editor import Editor
from app.modules.audit.service import AuditService, changes_between
from app.modules.content.repository import ContentRepository
from app.modules.content.schemas import ContentFilters, stored
from app.modules.media.service import MediaUses


def missing(path: str) -> FieldError:
    return FieldError(path=path, code="not_found", message="This item no longer exists.")


def image_id(ref: dict[str, Any] | None, key: str = "mediaId") -> UUID | None:
    """The image a stored JSON field names."""
    value = ref.get(key) if ref else None
    return UUID(value) if value else None


def shown[Out: AdminMetaOut](out: type[Out], item: Any, **worked_out: Any) -> Out:
    """The item's own fields, with those that are not stored."""
    fields = {name: getattr(item, name) for name in out.model_fields if name not in worked_out}
    return out.model_validate(fields | worked_out)


def _keep_share_image(item: Any, values: dict[str, Any]) -> dict[str, Any]:
    """The forms do not send `seo.ogImageId`: left out, it stays as it is."""
    seo, old = values.get("seo"), image_id(getattr(item, "seo", None), "ogImageId")
    if seo is None or old is None or "og_image_id" in seo.model_fields_set:
        return values
    return values | {"seo": seo.model_copy(update={"og_image_id": old})}


@dataclass(frozen=True)
class Ref:
    """One item this one points at. `needed`: it must be published before this one is."""

    path: str
    model: type[ContentColumns]
    id: UUID
    needed: bool = True


# PostgreSQL's codes for what an IntegrityError was about.
# ON DELETE RESTRICT has its own code (23001) since version 18.
_FOREIGN_KEY, _UNIQUE = ("23503", "23001"), ("23505",)


def _violates(error: IntegrityError, codes: tuple[str, ...]) -> bool:
    return getattr(error.orig, "sqlstate", None) in codes


def _slug_taken() -> ConflictError:
    message = "This address is already used."
    fields = [FieldError(path="slug", code="slug_taken", message=message)]
    return ConflictError(code=ErrorCode.SLUG_TAKEN, fields=fields)


@dataclass(frozen=True)
class Draft:
    entity: str
    id: UUID
    title: str
    updated_at: datetime


class ContentService[Model: ContentColumns, Out: AdminMetaOut](ABC):
    # The name in the audit log and in an image's `usedBy`.
    entity: ClassVar[str]
    # The column an item is called by.
    title: ClassVar[str]
    # Sort name -> what to order by.
    sorts: ClassVar[Mapping[str, Any]]
    searched: ClassVar[Sequence[Any]]
    # Set by the constructor of each type.
    model: type[Model]

    def __init__(self, session: AsyncSession, services: Services) -> None:
        self.session = session
        self.services = services
        self.repo = ContentRepository(session, self.model)
        self.clock = services.clock
        self.audit = AuditService(session, services.clock)
        self.media = MediaUses(session, services.storage)

    # ---- what a content type says about itself

    @abstractmethod
    async def out(self, items: list[Model]) -> list[Out]:
        """As the admin sees them."""

    def columns(self, values: dict[str, Any]) -> dict[str, Any]:
        """The checked fields as column values. Fields kept elsewhere are left out."""
        return {name: stored(value) for name, value in values.items()}

    def conditions(self, filters: Any) -> list[ColumnElement[bool]]:
        """The type's own list filters."""
        return []

    async def check(self, item: Model, values: dict[str, Any]) -> list[FieldError]:
        """What the schema cannot see. `item` is as stored, or a new one without fields."""
        return []

    async def save_links(self, item: Model, values: dict[str, Any]) -> None:  # noqa: B027
        """Links kept in their own table."""

    async def refs(self, item: Model) -> list[Ref]:
        """What the saved item points at."""
        return []

    def images(self, item: Model) -> dict[str, UUID | None]:
        """Field path -> image."""
        return {}

    def published_users(self, item: Model) -> list[ColumnElement[bool]]:
        """Each condition finds published items that point at this one."""
        return []

    def not_ready(self, item: Model) -> list[FieldError]:
        """Why the item itself may not be published yet."""
        return []

    # ---- reading

    async def one(self, item: Model) -> Out:
        return (await self.out([item]))[0]

    async def _json(self, item: Model) -> dict[str, Any]:
        return (await self.one(item)).model_dump(mode="json", by_alias=True)

    async def page(self, filters: ContentFilters) -> tuple[list[Out], int]:
        conditions = self.conditions(filters)
        if filters.q is not None:
            conditions.append(has_words(filters.q, *self.searched))
        if filters.status is not None:
            conditions.append(self.model.status == filters.status)
        items, total = await self.repo.page(
            conditions,
            ordering(filters.sort, self.sorts),  # type: ignore[attr-defined]
            limit=filters.page_size,
            offset=filters.offset,
        )
        return await self.out(items), total

    async def get(self, item_id: UUID) -> Out:
        item = await self.repo.by_id(item_id)
        if item is None:
            raise NotFoundError
        return await self.one(item)

    async def _locked(self, item_id: UUID) -> Model:
        item = await self.repo.locked(item_id)
        if item is None:
            raise NotFoundError
        return item

    async def published(self, ids: Collection[UUID]) -> set[UUID]:
        """The ones among `ids` that visitors can see."""
        return await self.repo.published(ids) if ids else set()

    # ---- writing

    async def _apply(self, item: Model, values: dict[str, Any]) -> None:
        """Check the new values and save them with everything that hangs on them."""
        old_slug: Any = getattr(item, "slug", None)
        slug: Any = values.get("slug", old_slug)
        if slug != old_slug and await self.repo.slug_taken(slug, item.id):
            raise _slug_taken()
        problems = await self.check(item, values)
        if problems:
            raise ValidationFailedError(fields=problems)
        values = _keep_share_image(item, values)
        for name, value in self.columns(values).items():
            setattr(item, name, value)
        try:
            await self.repo.save(item)
        except IntegrityError as error:  # someone else was faster
            if _violates(error, _UNIQUE):
                raise _slug_taken() from None
            if _violates(error, _FOREIGN_KEY):  # only a route can: it moves while in use
                message = "A destination or a package uses this route."
                fields = [FieldError(path="destinationId", code="in_use", message=message)]
                raise ConflictError(code=ErrorCode.IN_USE, fields=fields) from None
            raise
        await self.save_links(item, values)
        if slug != old_slug:
            if item.status == "published":
                await self.repo.free_old_slug(self.entity, slug)
            if item.published_at is not None and old_slug is not None:
                await self.repo.remember_slug(self.entity, old_slug, item.id)
        title = getattr(item, self.title)
        await self.media.set(self.entity, str(item.id), title, self.images(item))

    async def _statuses(self, refs: list[Ref], *, hold: bool) -> dict[UUID, str]:
        found: dict[UUID, str] = {}
        for model in dict.fromkeys(ref.model for ref in refs):
            ids = {ref.id for ref in refs if ref.model is model}
            found |= await self.repo.statuses(model, ids, hold=hold)
        return found

    async def missing_refs(self, refs: list[Ref]) -> list[FieldError]:
        """The ones that do not exist. The others cannot be deleted before the end."""
        found = await self._statuses(refs, hold=False)
        return [missing(ref.path) for ref in refs if ref.id not in found]

    async def _refuse_unpublished(self, refs: list[Ref]) -> None:
        """What a visitor can see must not lead to something they cannot. The status of
        these items stays as it is until this change is saved."""
        needed = [ref for ref in refs if ref.needed]
        statuses = await self._statuses(needed, hold=True)
        fields = [
            FieldError(
                path=ref.path, code="unpublished_dependency", message="Publish this item first."
            )
            for ref in needed
            if statuses.get(ref.id) != "published"
        ]
        if fields:
            raise ValidationFailedError(code=ErrorCode.UNPUBLISHED_DEPENDENCY, fields=fields)

    async def create(self, editor: Editor, body: RequestModel) -> Out:
        await self.repo.take_turn()
        item = self.model(**new_content(self.clock.now(), editor.id))
        await self._apply(item, {name: getattr(body, name) for name in type(body).model_fields})
        await editor.record(self.audit, "create", (self.entity, item.id))
        after = await self.one(item)
        await self.session.commit()
        return after

    async def take_turn(self) -> None:
        """For `load`: nobody else changes content until the transaction ends."""
        await self.repo.take_turn()

    async def load(self, item_id: UUID, body: RequestModel, *, publish: bool = True) -> None:
        """Save an item of the starting content (app/seed.py), published or a draft, with its
        own id, in the caller's transaction. The caller takes the turn, loads what the item
        points at, and writes the audit entry. Loading an item again replaces its fields."""
        now = self.clock.now()
        shown = {"status": "published", "published_at": now} if publish else {}
        item = await self.repo.by_id(item_id) or self.model(
            **new_content(now, None) | {"id": item_id} | shown
        )
        await self._apply(item, {name: getattr(body, name) for name in type(body).model_fields})

    async def newest_drafts(self, limit: int) -> list[Draft]:
        """What is not published yet, for the dashboard."""
        return [
            Draft(self.entity, item.id, getattr(item, self.title), item.updated_at)
            for item in await self.repo.newest_drafts(limit)
        ]

    async def exists_any(self, ids: Collection[UUID]) -> bool:
        return await self.repo.exists(self.model.id.in_(ids))

    async def update(self, editor: Editor, item_id: UUID, body: RequestModel) -> Out:
        """Only the fields that were sent. A published item changes for visitors at once."""
        await self.repo.take_turn()
        item = await self._locked(item_id)
        before = await self._json(item)
        check_version(item, cast("Any", body).version, lambda: before)
        old_refs = {ref.id for ref in await self.refs(item)}
        sent = {name: getattr(body, name) for name in body.model_fields_set if name != "version"}
        await self._apply(item, sent)
        if item.status == "published":
            new_refs = [ref for ref in await self.refs(item) if ref.id not in old_refs]
            await self._refuse_unpublished(new_refs)
        touch(item, self.clock.now(), editor.id)
        await self.session.flush()
        after = await self.one(item)
        changes = changes_between(before, after.model_dump(mode="json", by_alias=True))
        await editor.record(self.audit, "update", (self.entity, item.id), changes)
        await self.session.commit()
        return after

    async def set_status(
        self, editor: Editor, item_id: UUID, action: StatusAction, version: int
    ) -> Out:
        await self.repo.take_turn()
        item = await self._locked(item_id)
        before = await self._json(item)
        check_version(item, version, lambda: before)
        change_status(item, action, self.clock.now(), editor.id)
        if action == "publish":
            problems = self.not_ready(item)
            if problems:
                raise ValidationFailedError(code=ErrorCode.UNPUBLISHED_DEPENDENCY, fields=problems)
            await self._refuse_unpublished(await self.refs(item))
            slug: Any = getattr(item, "slug", None)
            if slug is not None:  # until now it may have led to another item
                await self.repo.free_old_slug(self.entity, slug)
        if action == "archive":
            for condition in self.published_users(item):
                if await self.repo.exists(condition):
                    raise ConflictError(code=ErrorCode.IN_USE)
        await self.session.flush()
        after = await self.one(item)
        await editor.record(self.audit, action, (self.entity, item.id))
        await self.session.commit()
        return after

    async def delete(self, editor: Editor, item_id: UUID) -> None:
        """Only an item visitors never saw and nothing points at (CI-07)."""
        await self.repo.take_turn()
        item = await self._locked(item_id)
        if item.published_at is not None:
            raise ConflictError(code=ErrorCode.IN_USE)
        entity = (self.entity, item.id)
        await self.media.set(self.entity, str(item.id), "", {})
        await self.repo.forget_slugs(self.entity, item.id)
        try:
            await self.repo.delete(item)
        except IntegrityError as error:
            if not _violates(error, _FOREIGN_KEY):
                raise
            raise ConflictError(code=ErrorCode.IN_USE) from None
        await editor.record(self.audit, "delete", entity)
        await self.session.commit()
