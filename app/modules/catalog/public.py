"""The catalogue as visitors see it. Only reads."""

import re
from collections.abc import Collection, Iterable, Mapping
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dates import nepal_date
from app.core.errors import NotFoundError
from app.core.schemas import ResponseModel
from app.core.services import Services
from app.core.text import fold
from app.modules.bookings.holds import HoldService
from app.modules.catalog.models import Departure, Destination, Guide, Package
from app.modules.catalog.public_repository import Entity, PublicCatalogRepository
from app.modules.catalog.repository import CatalogRepository
from app.modules.catalog.schemas import (
    PublicDepartureOut,
    PublicDestinationDetailOut,
    PublicDestinationOut,
    PublicDestinationQuery,
    PublicGuideDetailOut,
    PublicGuideOut,
    PublicGuideQuery,
    PublicPackageDetailOut,
    PublicPackageQuery,
    PublicPackageSummaryOut,
)
from app.modules.content.schemas import AddressOut
from app.modules.media.service import MediaUses, image_ids, public_image
from app.modules.site.schemas import RegionOut
from app.modules.site.service import SiteService

_SLUG = re.compile(r"[a-z0-9-]{1,80}")


def possible_slug(slug: str) -> str:
    """An address no item can have is simply not found."""
    if not _SLUG.fullmatch(slug):
        raise NotFoundError
    return slug


def _shown[Out: ResponseModel](out: type[Out], item: Any, **worked_out: Any) -> Out:
    fields = {name: getattr(item, name) for name in out.model_fields if name not in worked_out}
    return out.model_validate(fields | worked_out)


def _departure(item: Departure, ended: Mapping[UUID, int]) -> PublicDepartureOut:
    """`ended`: seats by date whose hold has ended without being released yet."""
    unbooked = item.seats_total - item.seats_booked
    left = min(item.seats_left + ended.get(item.id, 0), unbooked)
    status: Literal["open", "sold_out", "cancelled"]
    if item.status == "cancelled":
        status = "cancelled"
    else:
        status = "open" if item.status == "open" and left > 0 else "sold_out"
    return _shown(PublicDepartureOut, item, status=status, seats_left=left)


class PublicCatalog:
    def __init__(self, session: AsyncSession, services: Services) -> None:
        self.repo = PublicCatalogRepository(session)
        self.catalog = CatalogRepository(session)
        self.media = MediaUses(session, services.storage)
        self.site = SiteService(session, services)
        self.clock = services.clock
        self.holds = HoldService(session, services.clock)

    # ---- projections: a fixed number of queries for any number of items

    async def _destinations(self, items: list[Destination]) -> list[PublicDestinationOut]:
        if not items:
            return []
        refs = [ref for item in items for ref in (item.cover_image, *item.gallery)]
        images = await self.media.public_images(image_ids(refs))
        prices = await self.catalog.from_prices({item.id for item in items})
        routes = await self.repo.route_days(
            {item.reference_route_id for item in items if item.reference_route_id}
        )
        return [
            _shown(
                PublicDestinationOut,
                item,
                route=routes.get(item.reference_route_id, []) if item.reference_route_id else [],
                cover_image=public_image(images, item.cover_image),
                gallery=[shown for ref in item.gallery if (shown := public_image(images, ref))],
                from_price=prices.get(item.id),
            )
            for item in items
        ]

    async def _guides(self, items: Iterable[Guide]) -> dict[UUID, PublicGuideOut]:
        guides = {item.id: item for item in items}
        if not guides:
            return {}
        images = await self.media.public_images(image_ids(g.photo for g in guides.values()))
        places = await self.repo.places_of_guides(guides)
        return {
            item.id: _shown(
                PublicGuideOut,
                item,
                photo=public_image(images, item.photo),
                destination_ids=places.get(item.id, []),
            )
            for item in guides.values()
        }

    async def _package_parts(self, items: list[Package]) -> dict[UUID, dict[str, Any]]:
        """What a package shows that is not in its own row."""
        images = await self.media.public_images(image_ids(item.cover_image for item in items))
        routes = await self.repo.route_days({item.route_id for item in items})
        linked = await self.repo.guides_of_packages([item.id for item in items])
        guides = await self._guides(guide for found in linked.values() for guide in found)
        return {
            item.id: {
                "itinerary": routes.get(item.route_id, []),
                "cover_image": public_image(images, item.cover_image),
                "guide_ids": [guide.id for guide in linked.get(item.id, [])],
                "guides": [guides[guide.id] for guide in linked.get(item.id, [])],
            }
            for item in items
        }

    async def _summaries(self, items: list[Package]) -> list[PublicPackageSummaryOut]:
        if not items:
            return []
        parts = await self._package_parts(items)
        today = nepal_date(self.clock.now())
        ended = await self.holds.ended_seats()
        dates = await self.repo.next_departures([item.id for item in items], today, ended)
        return [
            _shown(
                PublicPackageSummaryOut,
                item,
                **parts[item.id],
                next_departure=_departure(dates[item.id], ended) if item.id in dates else None,
            )
            for item in items
        ]

    async def _region_id(self, slug: str | None) -> UUID | None:
        if slug is None:
            return None
        regions = await self.site.regions()
        return next((region.id for region in regions if region.slug == slug), None)

    async def _region(self, region_id: UUID) -> RegionOut:
        return next(region for region in await self.site.regions() if region.id == region_id)

    async def _found(self, entity: Entity, slug: str) -> Any:
        item = await self.repo.by_slug(entity, possible_slug(slug))
        if item is None:
            raise NotFoundError
        return item

    # ---- what the endpoints answer

    async def destinations(
        self, query: PublicDestinationQuery
    ) -> tuple[list[PublicDestinationOut], int]:
        regions = await self.site.regions()
        words = [
            (word, {region.id for region in regions if word in fold(region.name)})
            for word in fold(query.q or "").split()
        ]
        region = next((region.id for region in regions if region.slug == query.region), None)
        items, total = await self.repo.destinations(query, region, words)
        return await self._destinations(items), total

    async def destination(self, slug: str) -> PublicDestinationDetailOut:
        item: Destination = await self._found("destination", slug)
        packages = await self.repo.packages_at(item.id)
        guides = await self.repo.guides_at(item.id, [package.id for package in packages])
        (shown,) = await self._destinations([item])
        return _shown(
            PublicDestinationDetailOut,
            shown,
            region=await self._region(item.region_id),
            packages=await self._summaries(packages),
            guides=list((await self._guides(guides)).values()),
        )

    async def packages(
        self, query: PublicPackageQuery
    ) -> tuple[list[PublicPackageSummaryOut], int]:
        region = await self._region_id(query.region)
        today = nepal_date(self.clock.now())
        words = fold(query.q or "").split()
        items, total = await self.repo.packages(
            query, region, words, today, await self.holds.ended_seats()
        )
        return await self._summaries(items), total

    async def package(self, slug: str) -> PublicPackageDetailOut:
        item: Package = await self._found("package", slug)
        place = await self.repo.destination(item.destination_id)
        if place is None:  # taken back a moment ago
            raise NotFoundError
        dates = await self.repo.departures(item.id, nepal_date(self.clock.now()))
        ended = await self.holds.ended_seats()
        (destination,) = await self._destinations([place])
        return _shown(
            PublicPackageDetailOut,
            item,
            **(await self._package_parts([item]))[item.id],
            destination=destination,
            region=await self._region(place.region_id),
            departures=[_departure(date, ended) for date in dates],
        )

    async def guides(self, query: PublicGuideQuery) -> tuple[list[PublicGuideOut], int]:
        items, total = await self.repo.guides(query, fold(query.q or "").split())
        return list((await self._guides(items)).values()), total

    async def guide(self, slug: str) -> PublicGuideDetailOut:
        item: Guide = await self._found("guide", slug)
        shown = (await self._guides([item]))[item.id]
        places = await self.repo.destinations_of_guide(item.id)
        return _shown(
            PublicGuideDetailOut,
            shown,
            destinations=await self._destinations(places),
            packages=await self._summaries(await self.repo.packages_with(item.id)),
        )

    # ---- for the other public content

    async def id_of(self, entity: Entity, slug: str) -> UUID | None:
        item = await self.repo.by_slug(entity, slug)
        return item.id if item else None

    async def destination_slugs(self, ids: Collection[UUID]) -> dict[UUID, str]:
        """Of those visitors can see."""
        return await self.repo.destination_slugs(ids) if ids else {}

    async def addresses(self, entity: Entity) -> list[AddressOut]:
        return [AddressOut.model_validate(row) for row in await self.repo.addresses(entity)]
