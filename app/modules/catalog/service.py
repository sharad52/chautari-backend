"""The rules of destinations, routes, guides and packages."""

from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy import ColumnElement, and_, exists, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dates import nepal_date
from app.core.errors import FieldError
from app.core.services import Services
from app.modules.catalog.models import (
    Destination,
    Guide,
    GuideDestination,
    Package,
    PackageGuide,
    Route,
)
from app.modules.catalog.prices import from_price
from app.modules.catalog.repository import CatalogRepository
from app.modules.catalog.schemas import (
    AdminDestinationOut,
    AdminGuideOut,
    AdminPackageOut,
    AdminRouteOut,
    DestinationFilters,
    GuideFilters,
    PackageFilters,
    RouteFilters,
)
from app.modules.content.service import ContentService, Ref, image_id, missing, shown
from app.modules.site.service import SiteService


def _other_destination(path: str) -> FieldError:
    return FieldError(path=path, code="mismatch", message="Choose a route of this destination.")


def destination_ref(path: str, item_id: UUID) -> Ref:
    """For content of other modules that points at a destination."""
    return Ref(path, Destination, item_id, needed=False)


def package_ref(path: str, item_id: UUID) -> Ref:
    return Ref(path, Package, item_id, needed=False)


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
        return [
            and_(Destination.reference_route_id == item.id, Destination.status == "published"),
            and_(Package.route_id == item.id, Package.status == "published"),
        ]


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
        ids = [item.id for item in items]
        prices = await self.catalog.published_prices(ids)
        counts = await self.catalog.package_counts(ids)
        return [
            shown(
                AdminDestinationOut,
                item,
                from_price=from_price(prices.get(item.id, [])),
                package_count=counts.get(item.id, 0),
                booking_count=0,
            )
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

    def published_users(self, item: Destination) -> list[ColumnElement[bool]]:
        return [and_(Package.destination_id == item.id, Package.status == "published")]


class GuideService(ContentService[Guide, AdminGuideOut]):
    entity = "guide"
    title = "name"
    model = Guide
    sorts: ClassVar = {
        "name": (func.lower(Guide.name),),
        "updatedAt": (Guide.updated_at,),
        "experience": (Guide.years_experience,),
    }
    searched: ClassVar = (Guide.name, Guide.slug, Guide.bio)

    async def _places(self, items: list[Guide]) -> dict[UUID, list[UUID]]:
        link = GuideDestination
        ids = [item.id for item in items]
        return await self.repo.linked(link.guide_id, link.destination_id, link.position, ids)

    async def out(self, items: list[Guide]) -> list[AdminGuideOut]:
        places = await self._places(items)
        return [shown(AdminGuideOut, item, destination_ids=places[item.id]) for item in items]

    def columns(self, values: dict[str, Any]) -> dict[str, Any]:
        return super().columns({k: v for k, v in values.items() if k != "destination_ids"})

    def conditions(self, filters: GuideFilters) -> list[ColumnElement[bool]]:
        found: list[ColumnElement[bool]] = []
        if filters.destination_id is not None:
            found.append(
                exists().where(
                    GuideDestination.guide_id == Guide.id,
                    GuideDestination.destination_id == filters.destination_id,
                )
            )
        if filters.language is not None:
            found.append(Guide.languages.contains([filters.language]))
        if filters.availability is not None:
            found.append(Guide.availability == filters.availability)
        return found

    async def check(self, item: Guide, values: dict[str, Any]) -> list[FieldError]:
        places = values.get("destination_ids", ())
        refs = [Ref(f"destinationIds.{n}", Destination, place) for n, place in enumerate(places)]
        return await self.missing_refs(refs)

    async def save_links(self, item: Guide, values: dict[str, Any]) -> None:
        if "destination_ids" in values:
            rows = [
                {"guide_id": item.id, "destination_id": place, "position": position}
                for position, place in enumerate(values["destination_ids"])
            ]
            await self.repo.replace_links(GuideDestination.guide_id, item.id, rows)

    def images(self, item: Guide) -> dict[str, UUID | None]:
        return {"photo.mediaId": image_id(item.photo)}

    def published_users(self, item: Guide) -> list[ColumnElement[bool]]:
        return [
            and_(
                PackageGuide.guide_id == item.id,
                PackageGuide.package_id == Package.id,
                Package.status == "published",
            )
        ]


class PackageService(ContentService[Package, AdminPackageOut]):
    entity = "package"
    title = "title"
    model = Package
    sorts: ClassVar = {
        "title": (func.lower(Package.title),),
        "updatedAt": (Package.updated_at,),
        "duration": (Package.duration_days,),
        # Amounts of two currencies cannot be compared: one after the other.
        "price": (Package.price_currency, Package.price_amount),
    }
    searched: ClassVar = (Package.title, Package.slug)

    def __init__(self, session: AsyncSession, services: Services) -> None:
        super().__init__(session, services)
        self.catalog = CatalogRepository(session)

    async def _guides(self, items: list[Package]) -> dict[UUID, list[UUID]]:
        link = PackageGuide
        ids = [item.id for item in items]
        return await self.repo.linked(link.package_id, link.guide_id, link.position, ids)

    async def out(self, items: list[Package]) -> list[AdminPackageOut]:
        guides = await self._guides(items)
        today = nepal_date(self.clock.now())
        dates = await self.catalog.next_open_dates([item.id for item in items], today)
        return [
            shown(
                AdminPackageOut,
                item,
                guide_ids=guides[item.id],
                next_departure_date=dates.get(item.id),
                booking_count=0,
            )
            for item in items
        ]

    def columns(self, values: dict[str, Any]) -> dict[str, Any]:
        columns = super().columns({k: v for k, v in values.items() if k != "guide_ids"})
        price, group = columns.pop("price_per_person", None), columns.pop("group_size", None)
        if price is not None:
            columns |= {"price_amount": price["amount"], "price_currency": price["currency"]}
        if group is not None:
            columns |= {"group_min": group["min"], "group_max": group["max"]}
        return columns

    def conditions(self, filters: PackageFilters) -> list[ColumnElement[bool]]:
        found: list[ColumnElement[bool]] = []
        if filters.destination_id is not None:
            found.append(Package.destination_id == filters.destination_id)
        if filters.guide_id is not None:
            found.append(
                exists().where(
                    PackageGuide.package_id == Package.id,
                    PackageGuide.guide_id == filters.guide_id,
                )
            )
        return found

    async def check(self, item: Package, values: dict[str, Any]) -> list[FieldError]:
        place_id = values.get("destination_id", item.destination_id)
        route_id = values.get("route_id", item.route_id)
        refs = [Ref("destinationId", Destination, place_id)]
        refs += [Ref(f"guideIds.{n}", Guide, g) for n, g in enumerate(values.get("guide_ids", ()))]
        problems = await self.missing_refs(refs)
        route = await self.catalog.route_facts(route_id)
        if route is None:
            problems.append(missing("routeId"))
        elif route.destination_id != place_id:
            problems.append(_other_destination("routeId"))
        elif values.get("duration_days", item.duration_days) < route.days:
            message = f"The route alone takes {route.days} days."
            problems.append(FieldError(path="durationDays", code="below_route", message=message))
        return problems

    async def save_links(self, item: Package, values: dict[str, Any]) -> None:
        if "guide_ids" in values:
            rows = [
                {"package_id": item.id, "guide_id": guide, "position": position}
                for position, guide in enumerate(values["guide_ids"])
            ]
            await self.repo.replace_links(PackageGuide.package_id, item.id, rows)

    async def refs(self, item: Package) -> list[Ref]:
        guides = (await self._guides([item]))[item.id]
        return [
            Ref("destinationId", Destination, item.destination_id),
            Ref("routeId", Route, item.route_id),
            *(Ref(f"guideIds.{n}", Guide, guide) for n, guide in enumerate(guides)),
        ]

    def images(self, item: Package) -> dict[str, UUID | None]:
        return {
            "coverImage.mediaId": image_id(item.cover_image),
            "seo.ogImageId": image_id(item.seo, "ogImageId"),
        }
