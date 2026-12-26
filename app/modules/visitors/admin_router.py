"""/admin/visitors for superadmins."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.core.db import SessionDep
from app.modules.admins.editor import EditorDep
from app.modules.admins.sessions import current_admin
from app.modules.visitors.admin import AdminVisitorService, VisitorAction
from app.modules.visitors.schemas import (
    AdminVisitorDetailOut,
    AdminVisitorOut,
    AdminVisitorPageOut,
    VisitorFilters,
)

admin_router = APIRouter(
    prefix="/admin/visitors", tags=["admin sales"], dependencies=[Depends(current_admin)]
)


def admin_visitor_service(request: Request, session: SessionDep) -> AdminVisitorService:
    state = request.app.state
    return AdminVisitorService(session, state.settings, state.services.clock)


AdminVisitorServiceDep = Annotated[AdminVisitorService, Depends(admin_visitor_service)]


@admin_router.get("")
async def list_visitors(
    filters: Annotated[VisitorFilters, Query()], service: AdminVisitorServiceDep
) -> AdminVisitorPageOut:
    items, total = await service.list(filters)
    return AdminVisitorPageOut.model_validate(filters.meta(total) | {"items": items})


@admin_router.get("/{id}")
async def get_visitor(
    id: UUID,  # noqa: A002
    service: AdminVisitorServiceDep,
) -> AdminVisitorDetailOut:
    return await service.get(id)


@admin_router.post("/{id}/{action}")
async def set_visitor_status(
    id: UUID,  # noqa: A002
    action: VisitorAction,
    editor: EditorDep,
    service: AdminVisitorServiceDep,
) -> AdminVisitorOut:
    return await service.set_status(editor, id, action)
