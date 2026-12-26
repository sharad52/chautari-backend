"""The rules of destinations and routes."""

from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy import ColumnElement, and_, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import FieldError
from app.core.services import Services
from app.modules.catalog.models import Destination, Route
from app.modules.catalog.repository import CatalogRepository
from app.modules.catalog.schemas import (
    AdminDestinationOut,
    AdminRouteOut,
    DestinationFilters,
    RouteFilters,
)
from app.modules.content.service import ContentService, Ref, image_id, missing, shown
from app.modules.site.service import SiteService


def _other_destination(path: str) -> FieldError:
    return FieldError(path=path, code="mismatch", message="Choose a route of this destination.")


class RouteService(ContentService[Route, AdminRouteOut]):
    entity = "route"
    title = "name"
    model = Route
    sorts: ClassVar = {"name": (func.lower(Route.name),), "updatedAt": (Route.updated_at,)}
    searched: ClassVar = (Route.name, Route.slug)

    async def out(self, items: list[Route]) -> list[AdminRouteOut]:
        return [shown(AdminRouteOut, item, duration_days=len(item.days)) for item in items]

    def conditions(self, filters: RouteFilters) -> list[ColumnElement[bool]]:
        if filters.destination_id is None:
            return []
        return [Route.destination_id == filters.destination_id]

    async def check(self, item: Route, values: dict[str, Any]) -> list[FieldError]:
        problems = [
            FieldError(path=f"days.{index}.day", code="order", message=f"This is day {index + 1}.")
            for index, day in enumerate(values.get("days", ()))
            if day.day != index + 1
        ]
        if "destination_id" in values:
            place = Ref("destinationId", Destination, values["destination_id"])
            problems += await self.missing_refs([place])
        return problems

    def published_users(self, item: Route) -> list[ColumnElement[bool]]:
        return [and_(Destination.reference_route_id == item.id, Destination.status == "published")]


class DestinationService(ContentService[Destination, AdminDestinationOut]):
    entity = "destination"
    title = "name"
    model = Destination
    sorts: ClassVar = {
        "name": (func.lower(Destination.name),),
        "updatedAt": (Destination.updated_at,),
        "popularity": (Destination.popularity,),
    }
    searched: ClassVar = (Destination.name, Destination.slug, Destination.summary)

    def __init__(self, session: AsyncSession, services: Services) -> None:
        super().__init__(session, services)
        self.catalog = CatalogRepository(session)
        self.site = SiteService(session, services)

    async def out(self, items: list[Destination]) -> list[AdminDestinationOut]:
        return [
            shown(AdminDestinationOut, item, from_price=None, package_count=0, booking_count=0)
            for item in items
        ]

    def columns(self, values: dict[str, Any]) -> dict[str, Any]:
        columns = super().columns(values)
        days = columns.pop("typical_days", None)
        if days is not None:
            columns |= {"typical_days_min": days["min"], "typical_days_max": days["max"]}
        return columns

    def conditions(self, filters: DestinationFilters) -> list[ColumnElement[bool]]:
        found = []
        if filters.region_id is not None:
            found.append(Destination.region_id == filters.region_id)
        if filters.difficulty is not None:
            found.append(Destination.difficulty == filters.difficulty)
        return found

    async def check(self, item: Destination, values: dict[str, Any]) -> list[FieldError]:
        problems = []
        if "region_id" in values and not await self.site.hold_region(values["region_id"]):
            problems.append(missing("regionId"))
        route_id: UUID | None = values.get("reference_route_id")
        if route_id is not None:
            route = await self.catalog.route_facts(route_id)
            if route is None:
                problems.append(missing("referenceRouteId"))
            elif route.destination_id != item.id:
                problems.append(_other_destination("referenceRouteId"))
        return problems

    async def refs(self, item: Destination) -> list[Ref]:
        if item.reference_route_id is None:
            return []
        return [Ref("referenceRouteId", Route, item.reference_route_id)]

    def images(self, item: Destination) -> dict[str, UUID | None]:
        pictures = {
            f"gallery.{index}.mediaId": image_id(ref) for index, ref in enumerate(item.gallery)
        }
        return pictures | {
            "coverImage.mediaId": image_id(item.cover_image),
            "seo.ogImageId": image_id(item.seo, "ogImageId"),
        }
