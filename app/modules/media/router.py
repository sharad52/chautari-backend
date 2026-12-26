"""/admin/media endpoints."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException

from app.core.bff import RequestMetaDep
from app.core.db import SessionDep
from app.core.errors import FieldError, ValidationFailedError
from app.core.ratelimit import visitor_limiter
from app.modules.admins.sessions import CurrentAdminDep, RecentReauthDep, current_admin
from app.modules.media.schemas import MediaFilters, MediaOut, MediaPageOut, MediaUpdateIn
from app.modules.media.service import MediaService

router = APIRouter(
    prefix="/admin/media", tags=["admin content"], dependencies=[Depends(current_admin)]
)

UPLOAD_BODY = {
    "required": True,
    "content": {
        "multipart/form-data": {
            "schema": {
                "type": "object",
                "required": ["file"],
                "properties": {
                    "file": {"type": "string", "format": "binary"},
                    "defaultAlt": {"type": "string", "maxLength": 200},
                },
            }
        }
    },
}


def media_service(request: Request, session: SessionDep) -> MediaService:
    state = request.app.state
    # The limit protects the server's processor, not a password: without Redis, let it pass.
    return MediaService(session, state.services, visitor_limiter(request), state.queue)


MediaServiceDep = Annotated[MediaService, Depends(media_service)]


@router.get("")
async def list_media(
    filters: Annotated[MediaFilters, Query()], service: MediaServiceDep
) -> MediaPageOut:
    items, total = await service.list(filters)
    return MediaPageOut.model_validate(filters.meta(total) | {"items": items})


# The body is read here and not by FastAPI, which would read all of it before looking at
# the session.
@router.post("", status_code=status.HTTP_201_CREATED, openapi_extra={"requestBody": UPLOAD_BODY})
async def upload_media(
    request: Request, current: CurrentAdminDep, meta: RequestMetaDep, service: MediaServiceDep
) -> MediaOut:
    try:
        async with request.form(max_files=1, max_fields=5) as form:
            file = form.get("file")
            if not isinstance(file, UploadFile):
                raise _no_file()
            fields: dict[str, Any] = {name: form[name] for name in form if name != "file"}
            data, filename = await file.read(), file.filename or ""
    except HTTPException:  # not a readable form
        raise _no_file() from None
    return await service.upload(current.admin, data, filename, fields, meta)


def _no_file() -> ValidationFailedError:
    missing = FieldError(path="file", code="missing", message="Choose an image to upload.")
    return ValidationFailedError(fields=[missing])


@router.get("/{id}")
async def get_media(id: UUID, service: MediaServiceDep) -> MediaOut:  # noqa: A002
    return await service.get(id)


@router.patch("/{id}")
async def update_media(
    id: UUID,  # noqa: A002
    body: MediaUpdateIn,
    current: CurrentAdminDep,
    meta: RequestMetaDep,
    service: MediaServiceDep,
) -> MediaOut:
    return await service.update(current.admin, id, body, meta)


@router.delete("/{id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_media(
    id: UUID,  # noqa: A002
    current: RecentReauthDep,
    meta: RequestMetaDep,
    service: MediaServiceDep,
) -> None:
    await service.delete(current.admin, id, meta)
