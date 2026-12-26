"""/admin endpoints of the catalogue."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status

from app.core.db import SessionDep
from app.modules.admins.editor import EditorDep, ReauthedEditorDep
from app.modules.admins.sessions import current_admin
from app.modules.catalog.departures import DepartureService
from app.modules.catalog.schemas import (
    AdminDepartureOut,
    AdminDestinationOut,
    AdminDestinationPageOut,
    AdminGuideOut,
    AdminGuidePageOut,
    AdminPackageOut,
    AdminPackagePageOut,
    AdminRouteOut,
    AdminRoutePageOut,
    DepartureIn,
    DepartureUpdateIn,
    DestinationFilters,
    DestinationIn,
    DestinationUpdateIn,
    GuideFilters,
    GuideIn,
    GuideUpdateIn,
    PackageFilters,
    PackageIn,
    PackageUpdateIn,
    RouteFilters,
    RouteIn,
    RouteUpdateIn,
)
from app.modules.catalog.service import (
    DestinationService,
    GuideService,
    PackageService,
    RouteService,
)
from app.modules.content.router import add_content_routes

admin_router = APIRouter(
    prefix="/admin", tags=["admin content"], dependencies=[Depends(current_admin)]
)


# Before the packages: their POST /packages/{id}/{action} would match "departures" too.
def departure_service(request: Request, session: SessionDep) -> DepartureService:
    return DepartureService(session, request.app.state.services)


DepartureServiceDep = Annotated[DepartureService, Depends(departure_service)]


@admin_router.get("/packages/{id}/departures")
async def list_departures(
    id: UUID,  # noqa: A002
    service: DepartureServiceDep,
) -> list[AdminDepartureOut]:
    return await service.list(id)


@admin_router.post("/packages/{id}/departures", status_code=status.HTTP_201_CREATED)
async def create_departure(
    id: UUID,  # noqa: A002
    body: DepartureIn,
    editor: EditorDep,
    service: DepartureServiceDep,
) -> AdminDepartureOut:
    return await service.create(editor, id, body)


# Cancelling needs a recent password check too; the service asks for it.
@admin_router.patch("/departures/{id}")
async def update_departure(
    id: UUID,  # noqa: A002
    body: DepartureUpdateIn,
    editor: EditorDep,
    service: DepartureServiceDep,
) -> AdminDepartureOut:
    return await service.update(editor, id, body)


@admin_router.delete("/departures/{id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_departure(
    id: UUID,  # noqa: A002
    editor: ReauthedEditorDep,
    service: DepartureServiceDep,
) -> None:
    await service.delete(editor, id)


add_content_routes(
    admin_router,
    "/destinations",
    DestinationService,
    filters=DestinationFilters,
    create=DestinationIn,
    update=DestinationUpdateIn,
    out=AdminDestinationOut,
    page=AdminDestinationPageOut,
    action_paths=True,
)
add_content_routes(
    admin_router,
    "/routes",
    RouteService,
    filters=RouteFilters,
    create=RouteIn,
    update=RouteUpdateIn,
    out=AdminRouteOut,
    page=AdminRoutePageOut,
)
add_content_routes(
    admin_router,
    "/guides",
    GuideService,
    filters=GuideFilters,
    create=GuideIn,
    update=GuideUpdateIn,
    out=AdminGuideOut,
    page=AdminGuidePageOut,
)
add_content_routes(
    admin_router,
    "/packages",
    PackageService,
    filters=PackageFilters,
    create=PackageIn,
    update=PackageUpdateIn,
    out=AdminPackageOut,
    page=AdminPackagePageOut,
)
