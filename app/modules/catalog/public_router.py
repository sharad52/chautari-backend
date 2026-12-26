"""/public/destinations, /public/packages and /public/guides."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.core.access import Access, declare
from app.core.db import SessionDep
from app.modules.catalog.public import PublicCatalog
from app.modules.catalog.schemas import (
    PublicDestinationDetailOut,
    PublicDestinationPageOut,
    PublicDestinationQuery,
    PublicGuideDetailOut,
    PublicGuidePageOut,
    PublicGuideQuery,
    PublicPackageDetailOut,
    PublicPackagePageOut,
    PublicPackageQuery,
)

public_router = APIRouter(
    prefix="/public", tags=["public content"], dependencies=[declare(Access.PUBLIC)]
)


def public_catalog(request: Request, session: SessionDep) -> PublicCatalog:
    return PublicCatalog(session, request.app.state.services)


CatalogDep = Annotated[PublicCatalog, Depends(public_catalog)]


@public_router.get("/destinations")
async def public_destinations(
    query: Annotated[PublicDestinationQuery, Query()], catalog: CatalogDep
) -> PublicDestinationPageOut:
    items, total = await catalog.destinations(query)
    return PublicDestinationPageOut.model_validate(query.meta(total) | {"items": items})


@public_router.get("/destinations/{slug}")
async def public_destination(slug: str, catalog: CatalogDep) -> PublicDestinationDetailOut:
    return await catalog.destination(slug)


@public_router.get("/packages")
async def public_packages(
    query: Annotated[PublicPackageQuery, Query()], catalog: CatalogDep
) -> PublicPackagePageOut:
    items, total = await catalog.packages(query)
    return PublicPackagePageOut.model_validate(query.meta(total) | {"items": items})


@public_router.get("/packages/{slug}")
async def public_package(slug: str, catalog: CatalogDep) -> PublicPackageDetailOut:
    return await catalog.package(slug)


@public_router.get("/guides")
async def public_guides(
    query: Annotated[PublicGuideQuery, Query()], catalog: CatalogDep
) -> PublicGuidePageOut:
    items, total = await catalog.guides(query)
    return PublicGuidePageOut.model_validate(query.meta(total) | {"items": items})


@public_router.get("/guides/{slug}")
async def public_guide(slug: str, catalog: CatalogDep) -> PublicGuideDetailOut:
    return await catalog.guide(slug)
