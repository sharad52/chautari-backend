"""Site settings, regions and the homepage: /admin and /public endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, status

from app.core.access import Access, declare
from app.core.db import SessionDep
from app.modules.admins.editor import EditorDep
from app.modules.admins.sessions import current_admin
from app.modules.catalog.service import DestinationService
from app.modules.content.router import service_of
from app.modules.editorial.service import FaqService, TestimonialService
from app.modules.site.schemas import (
    AdminSectionOut,
    AdminSiteSettingsOut,
    HomepageOrderIn,
    PublicSectionOut,
    PublicSiteSettingsOut,
    RegionOut,
    SectionUpdateIn,
    SiteSettingsIn,
)
from app.modules.site.service import SiteService

admin_router = APIRouter(
    prefix="/admin", tags=["admin content"], dependencies=[Depends(current_admin)]
)
public_router = APIRouter(
    prefix="/public", tags=["public content"], dependencies=[declare(Access.PUBLIC)]
)


def site_service(request: Request, session: SessionDep) -> SiteService:
    return SiteService(session, request.app.state.services)


SiteServiceDep = Annotated[SiteService, Depends(site_service)]


@admin_router.get("/site-settings")
async def get_site_settings(service: SiteServiceDep) -> AdminSiteSettingsOut:
    return await service.settings()


@admin_router.put("/site-settings")
async def replace_site_settings(
    body: SiteSettingsIn, editor: EditorDep, service: SiteServiceDep
) -> AdminSiteSettingsOut:
    return await service.replace_settings(editor, body)


@admin_router.get("/homepage")
async def get_homepage(service: SiteServiceDep) -> list[AdminSectionOut]:
    return await service.homepage()


@admin_router.patch("/homepage/sections/{type}")
async def update_homepage_section(
    type: str,  # noqa: A002  # the contract's name
    body: SectionUpdateIn,
    editor: EditorDep,
    service: SiteServiceDep,
) -> AdminSectionOut:
    return await service.update_section(editor, type, body)


@admin_router.put("/homepage/order", status_code=status.HTTP_204_NO_CONTENT)
async def order_homepage(body: HomepageOrderIn, editor: EditorDep, service: SiteServiceDep) -> None:
    await service.order_homepage(editor, body)


@public_router.get("/site-settings")
async def public_site_settings(service: SiteServiceDep) -> PublicSiteSettingsOut:
    return await service.public_settings()


@public_router.get("/homepage")
async def public_homepage(
    service: SiteServiceDep,
    destinations: Annotated[DestinationService, Depends(service_of(DestinationService))],
    testimonials: Annotated[TestimonialService, Depends(service_of(TestimonialService))],
    faqs: Annotated[FaqService, Depends(service_of(FaqService))],
) -> list[PublicSectionOut]:
    return await service.public_homepage(
        {
            "destinationIds": destinations.published,
            "testimonialIds": testimonials.published,
            "faqIds": faqs.published,
        }
    )


@public_router.get("/regions")
async def public_regions(service: SiteServiceDep) -> list[RegionOut]:
    return await service.regions()
