"""The media library. `MediaUses` is what other modules call; `MediaService` is behind
/admin/media."""

import asyncio
import hashlib
import re
import secrets
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime
from http import HTTPStatus
from typing import Any
from uuid import UUID

import structlog
from pydantic import ValidationError
from saq import Queue
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.bff import RequestMeta
from app.core.content import check_version
from app.core.errors import (
    AppError,
    ConflictError,
    ErrorCode,
    FieldError,
    NotFoundError,
    ValidationFailedError,
    validation_fields,
)
from app.core.ids import new_id
from app.core.outbox import add_outbox_message, kick_relay
from app.core.ratelimit import Limit, RateLimiter
from app.core.services import Services
from app.core.storage import PUBLIC_PREFIX, Storage
from app.modules.admins.models import AdminUser
from app.modules.admins.service import actor_of
from app.modules.audit.service import AuditService, Change, changes_between
from app.modules.media.images import BadImageError, ProcessedImage, process
from app.modules.media.jobs import DELETE_FILE
from app.modules.media.models import Media
from app.modules.media.repository import MediaRepository
from app.modules.media.schemas import (
    MediaFilters,
    MediaOut,
    MediaUpdateIn,
    MediaUseOut,
    PublicImageOut,
    UploadFormIn,
)

MAX_FILE_BYTES = 10 * 1024 * 1024
UPLOADS = Limit("media:upload", limit=60, window_s=3600)
# Two at once: a processor core each and, at 40 megapixels, 130 MB for a JPEG up to 610 MB
# for a see-through WebP. Leave the API 1.5 GB.
_AT_ONCE = asyncio.Semaphore(2)

logger = structlog.get_logger(__name__)


def _bad_file(message: str, code: str = "bad_type") -> ValidationFailedError:
    return ValidationFailedError(fields=[FieldError(path="file", code=code, message=message)])


def _shown_name(filename: str) -> str:
    """A tidy version of the uploaded name, for the library only."""
    name = re.split(r"[/\\]", filename)[-1]
    return re.sub(r"[^\w.-]+", "-", name, flags=re.ASCII)[:120] or "image"


def _new_key(image: ProcessedImage) -> str:
    return f"{PUBLIC_PREFIX}{secrets.token_hex(16)}.{image.extension}"


def _row(image: ProcessedImage, key: str, sha256: str, **values: Any) -> dict[str, Any]:
    return values | {
        "storage_key": key,
        "upload_sha256": sha256,
        "mime_type": image.mime_type,
        "bytes": len(image.data),
        "width": image.width,
        "height": image.height,
        "blur_data_url": image.blur_data_url,
        "version": 1,
    }


async def _discard(storage: Storage, key: str) -> None:
    """Best effort: a file without a record costs a little space and harms nothing."""
    try:
        await storage.delete(key)
    except Exception as error:  # noqa: BLE001
        logger.warning("media_file_left_behind", error=type(error).__name__)


async def _processed(data: bytes) -> ProcessedImage:
    try:
        async with _AT_ONCE:
            image = await asyncio.to_thread(process, data)
    except BadImageError as error:
        raise _bad_file(str(error)) from None
    if len(image.data) > MAX_FILE_BYTES:
        msg = "This image is too large in its format. Save it as JPEG or WebP and try again."
        raise _bad_file(msg, "too_large")
    return image


def image_ids(refs: Iterable[Mapping[str, Any] | None]) -> set[UUID]:
    """The images that stored `{mediaId, alt}` fields name."""
    return {UUID(ref["mediaId"]) for ref in refs if ref}


def public_image(
    images: Mapping[UUID, PublicImageOut], ref: Mapping[str, Any] | None
) -> PublicImageOut | None:
    """The image of such a field, with the text chosen where it is used."""
    image = images.get(UUID(ref["mediaId"])) if ref else None
    return image.model_copy(update={"alt": ref["alt"]}) if image and ref else None


class MediaUses:
    """Where images are used. Called in the transaction that saves the item."""

    def __init__(self, session: AsyncSession, storage: Storage) -> None:
        self.repo = MediaRepository(session)
        self.storage = storage
        self._loaded: list[str] = []

    async def set(
        self, entity_type: str, entity_id: str, title: str, images: Mapping[str, UUID | None]
    ) -> None:
        """Make `images` (field path -> image) all that this item uses. An unknown image is
        a 422 on its field. The images cannot be deleted before the transaction ends."""
        wanted = {path: media_id for path, media_id in images.items() if media_id is not None}
        found = await self.repo.hold(set(wanted.values()))
        missing = [
            FieldError(path=path, code="not_found", message="This image no longer exists.")
            for path, media_id in wanted.items()
            if media_id not in found
        ]
        if missing:
            raise ValidationFailedError(fields=missing)
        await self.repo.replace_uses(entity_type, entity_id, title, found)

    async def load(
        self, media_id: UUID, data: bytes, *, filename: str, default_alt: str, now: datetime
    ) -> tuple[UUID, bool]:
        """Store a photo of the starting content (app/seed.py). The id it has in the
        library, which is another one if the same file was there, and whether it is new."""
        sha256 = hashlib.sha256(data).hexdigest()
        existing = await self.repo.by_upload(sha256)
        if existing is not None:
            return existing.id, False
        image = await _processed(data)
        key = _new_key(image)
        self._loaded.append(key)
        await self.storage.put(key, image.data, image.mime_type)
        values = {"id": media_id, "filename": filename, "default_alt": default_alt}
        media = await self.repo.insert_if_new(_row(image, key, sha256, created_at=now, **values))
        if media is None:  # uploaded in the admin panel at this very moment
            raise ConflictError
        return media.id, True

    async def discard_loaded(self) -> None:
        """Remove the files `load` stored, when its transaction is not going to be saved."""
        for key in self._loaded:
            await _discard(self.storage, key)

    async def public_images(self, ids: Collection[UUID]) -> dict[UUID, PublicImageOut]:
        """The images as visitors see them, with their default text."""
        return {
            media.id: PublicImageOut(
                url=self.storage.url(media.storage_key),
                alt=media.default_alt,
                width=media.width,
                height=media.height,
                blur_data_url=media.blur_data_url,
                credit=media.credit,  # type: ignore[arg-type]  # validated when stored
            )
            for media in await self.repo.by_ids(ids)
        }


class MediaService:
    def __init__(
        self, session: AsyncSession, services: Services, limiter: RateLimiter, queue: Queue
    ) -> None:
        self.session = session
        self.repo = MediaRepository(session)
        self.storage = services.storage
        self.clock = services.clock
        self.audit = AuditService(session, services.clock)
        self.limiter = limiter
        self.queue = queue

    async def _out(self, items: list[Media]) -> list[MediaOut]:
        uses: dict[UUID, list[MediaUseOut]] = defaultdict(list)
        for use in await self.repo.uses_of([media.id for media in items]):
            uses[use.media_id].append(MediaUseOut.model_validate(use))
        columns = [name for name in MediaOut.model_fields if name not in {"url", "used_by"}]
        return [
            MediaOut.model_validate(
                {name: getattr(media, name) for name in columns}
                | {"url": self.storage.url(media.storage_key), "used_by": uses[media.id]}
            )
            for media in items
        ]

    async def _record(
        self,
        admin: AdminUser,
        action: str,
        media_id: UUID,
        meta: RequestMeta,
        changes: list[Change] | None = None,
    ) -> None:
        await self.audit.record(
            actor_of(admin),
            action,
            "success",
            meta=meta,
            entity=("media", str(media_id)),
            changes=changes or (),
        )

    async def list(self, filters: MediaFilters) -> tuple[list[MediaOut], int]:
        items, total = await self.repo.page(filters)
        return await self._out(items), total

    async def get(self, media_id: UUID) -> MediaOut:
        media = await self.repo.by_id(media_id)
        if media is None:
            raise NotFoundError
        return (await self._out([media]))[0]

    async def upload(
        self, admin: AdminUser, data: bytes, filename: str, form: dict[str, Any], meta: RequestMeta
    ) -> MediaOut:
        """Store a clean copy of an image. The same file again gives the first item."""
        try:
            default_alt = UploadFormIn.model_validate(form).default_alt
        except ValidationError as error:
            raise ValidationFailedError(fields=validation_fields(error.errors())) from None
        if len(data) > MAX_FILE_BYTES:
            raise AppError(
                status_code=HTTPStatus.REQUEST_ENTITY_TOO_LARGE, code=ErrorCode.PAYLOAD_TOO_LARGE
            )
        await self.limiter.hit(UPLOADS, str(admin.id))
        sha256 = hashlib.sha256(data).hexdigest()
        existing = await self.repo.by_upload(sha256)
        if existing is not None:
            return (await self._out([existing]))[0]
        await self.session.commit()  # hold no database connection during the slow part
        image = await _processed(data)
        key = _new_key(image)
        await self.storage.put(key, image.data, image.mime_type)
        try:
            media = await self.repo.insert_if_new(
                _row(
                    image,
                    key,
                    sha256,
                    id=new_id(),
                    filename=_shown_name(filename),
                    default_alt=default_alt,
                    created_at=self.clock.now(),
                    created_by=admin.id,
                )
            )
            if media is not None:
                await self._record(admin, "media.upload", media.id, meta)
                await self.session.flush()
        except Exception:
            await _discard(self.storage, key)
            raise
        if media is not None:
            # If this fails the record may still be saved, so the file stays: one too many
            # harms nothing, one too few is a broken picture.
            await self.session.commit()
        else:  # the same file was uploaded at the same moment
            await _discard(self.storage, key)
            media = await self.repo.by_upload(sha256)
            if media is None:
                raise ConflictError
        return (await self._out([media]))[0]

    async def _locked(self, media_id: UUID) -> Media:
        media = await self.repo.locked(media_id)
        if media is None:
            raise NotFoundError
        return media

    async def update(
        self, admin: AdminUser, media_id: UUID, body: MediaUpdateIn, meta: RequestMeta
    ) -> MediaOut:
        media = await self._locked(media_id)
        (before,) = await self._out([media])
        check_version(media, body.version, lambda: before.model_dump(mode="json", by_alias=True))
        if "default_alt" in body.model_fields_set:
            media.default_alt = body.default_alt
        if "credit" in body.model_fields_set:
            media.credit = (
                body.credit.model_dump(by_alias=True, exclude_none=True) if body.credit else None
            )
        media.version += 1
        await self.session.flush()
        (after,) = await self._out([media])
        changes = changes_between(
            before.model_dump(mode="json", by_alias=True),
            after.model_dump(mode="json", by_alias=True),
        )
        await self._record(admin, "media.update", media.id, meta, changes)
        await self.session.commit()
        return after

    async def delete(self, admin: AdminUser, media_id: UUID, meta: RequestMeta) -> None:
        media = await self._locked(media_id)
        (current,) = await self._out([media])
        if current.used_by:
            raise ConflictError(
                code=ErrorCode.IN_USE, current=current.model_dump(mode="json", by_alias=True)
            )
        await self.repo.delete(media)
        await add_outbox_message(self.session, DELETE_FILE, {"key": media.storage_key})
        await self._record(admin, "media.delete", media.id, meta)
        await self.session.commit()
        await kick_relay(self.queue)
