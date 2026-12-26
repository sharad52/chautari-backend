"""The published pages, FAQs and testimonials."""

from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.content.repository import had_slug
from app.modules.editorial.models import Faq, Page, Testimonial


class PublicEditorialRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def page(self, slug: str) -> Page | None:
        """Also by an address the page had before."""
        query = select(Page).where(
            Page.status == "published", or_(Page.slug == slug, Page.id.in_(had_slug("page", slug)))
        )
        found: Page | None = await self.session.scalar(query)
        return found

    async def page_addresses(self) -> list[Any]:
        rows = await self.session.execute(
            select(Page.slug, Page.updated_at).where(Page.status == "published").order_by(Page.slug)
        )
        return list(rows)

    async def faqs(
        self, scope: str, destination_id: UUID | None = None, package_id: UUID | None = None
    ) -> list[Faq]:
        query = select(Faq).where(Faq.status == "published", Faq.scope_type == scope)
        if destination_id is not None:
            query = query.where(Faq.destination_id == destination_id)
        if package_id is not None:
            query = query.where(Faq.package_id == package_id)
        rows = await self.session.scalars(query.order_by(Faq.position, Faq.created_at, Faq.id))
        return list(rows)

    async def testimonials(
        self, destination_id: UUID | None, *, limit: int, offset: int
    ) -> tuple[list[Testimonial], int]:
        found = select(Testimonial).where(Testimonial.status == "published")
        if destination_id is not None:
            found = found.where(Testimonial.destination_id == destination_id)
        total = await self.session.scalar(select(func.count()).select_from(found.subquery())) or 0
        if offset >= total:
            return [], total
        rows = await self.session.scalars(
            found.order_by(
                Testimonial.trip_month.desc(), Testimonial.created_at.desc(), Testimonial.id
            )
            .limit(limit)
            .offset(offset)
        )
        return list(rows), total
