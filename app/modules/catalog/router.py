"""/admin endpoints of the catalogue."""

from fastapi import APIRouter, Depends

from app.modules.admins.sessions import current_admin
from app.modules.catalog.schemas import (
    AdminDestinationOut,
    AdminDestinationPageOut,
    AdminRouteOut,
    AdminRoutePageOut,
    DestinationFilters,
    DestinationIn,
    DestinationUpdateIn,
    RouteFilters,
    RouteIn,
    RouteUpdateIn,
)
from app.modules.catalog.service import DestinationService, RouteService
from app.modules.content.router import add_content_routes

admin_router = APIRouter(
    prefix="/admin", tags=["admin content"], dependencies=[Depends(current_admin)]
)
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
