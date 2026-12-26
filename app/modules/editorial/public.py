"""Pages, FAQs, testimonials and the sitemap as visitors see them. Only reads."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.access import Access, declare
from app.core.db import SessionDep
from app.core.errors import NotFoundError
from app.core.services import Services
from app.modules.catalog.public import PublicCatalog, possible_slug
from app.modules.content.schemas import AddressOut
from app.modules.editorial.repository import PublicEditorialRepository
from app.modules.editorial.schemas import (
    PublicFaqOut,
    PublicFaqQuery,
    PublicPageOut,
    PublicTestimonialOut,
    PublicTestimonialPageOut,
    PublicTestimonialQuery,
    SitemapOut,
)
from app.modules.media.service import MediaUses, image_ids, public_image


class PublicEditorial:
    def __init__(self, session: AsyncSession, services: Services) -> None:
        self.repo = PublicEditorialRepository(session)
        self.catalog = PublicCatalog(session, services)
        self.media = MediaUses(session, services.storage)

    async def page(self, slug: str) -> PublicPageOut:
        page = await self.repo.page(possible_slug(slug))
        if page is None:
            raise NotFoundError
        return PublicPageOut.model_validate(page)

    async def faqs(self, query: PublicFaqQuery) -> list[PublicFaqOut]:
        """Of a place visitors cannot see, or that is not there: none."""
        if query.scope == "general":
            found = await self.repo.faqs("general")
        else:
            place = await self.catalog.id_of(query.scope, query.slug) if query.slug else None
            if place is None:
                return []
            found = await self.repo.faqs(query.scope, **{f"{query.scope}_id": place})
        return [PublicFaqOut.model_validate(faq) for faq in found]

    async def testimonials(
        self, query: PublicTestimonialQuery
    ) -> tuple[list[PublicTestimonialOut], int]:
        place = None
        if query.destination is not None:
            place = await self.catalog.id_of("destination", query.destination)
            if place is None:
                return [], 0
        found, total = await self.repo.testimonials(
            place, limit=query.page_size, offset=query.offset
        )
        images = await self.media.public_images(image_ids(item.photo for item in found))
        slugs = await self.catalog.destination_slugs(
            {item.destination_id for item in found if item.destination_id}
        )
        return [
            PublicTestimonialOut(
                id=item.id,
                author_name=item.author_name,
                author_country=item.author_country,
                quote=item.quote,
                rating=item.rating,
                trip_month=item.trip_month,
                destination_slug=slugs.get(item.destination_id) if item.destination_id else None,
                photo=public_image(images, item.photo),
            )
            for item in found
        ], total

    async def sitemap(self) -> SitemapOut:
        return SitemapOut(
            destinations=await self.catalog.addresses("destination"),
            packages=await self.catalog.addresses("package"),
            guides=await self.catalog.addresses("guide"),
            pages=[AddressOut.model_validate(row) for row in await self.repo.page_addresses()],
        )


public_router = APIRouter(
    prefix="/public", tags=["public content"], dependencies=[declare(Access.PUBLIC)]
)


def public_editorial(request: Request, session: SessionDep) -> PublicEditorial:
    return PublicEditorial(session, request.app.state.services)


EditorialDep = Annotated[PublicEditorial, Depends(public_editorial)]


@public_router.get("/pages/{slug}")
async def public_page(slug: str, editorial: EditorialDep) -> PublicPageOut:
    return await editorial.page(slug)


@public_router.get("/faqs")
async def public_faqs(
    query: Annotated[PublicFaqQuery, Query()], editorial: EditorialDep
) -> list[PublicFaqOut]:
    return await editorial.faqs(query)


@public_router.get("/testimonials")
async def public_testimonials(
    query: Annotated[PublicTestimonialQuery, Query()], editorial: EditorialDep
) -> PublicTestimonialPageOut:
    items, total = await editorial.testimonials(query)
    return PublicTestimonialPageOut.model_validate(query.meta(total) | {"items": items})


@public_router.get("/sitemap")
async def public_sitemap(editorial: EditorialDep) -> SitemapOut:
    return await editorial.sitemap()
