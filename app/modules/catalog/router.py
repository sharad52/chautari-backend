"""/admin endpoints of the catalogue."""

from fastapi import APIRouter, Depends

from app.modules.admins.sessions import current_admin
from app.modules.catalog.schemas import (
    AdminDestinationOut,
    AdminDestinationPageOut,
    AdminGuideOut,
    AdminGuidePageOut,
    AdminPackageOut,
    AdminPackagePageOut,
    AdminRouteOut,
    AdminRoutePageOut,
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
