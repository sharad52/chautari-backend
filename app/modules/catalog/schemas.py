"""Bodies of the catalogue endpoints, matching docs/api/openapi.yaml."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from app.core.content import AdminMetaOut
from app.core.fields import (
    DaysRange,
    ImageRefIn,
    MoneyOut,
    SeoIn,
    Slug,
    Version,
    plain_block,
    plain_text,
    rich_text,
    unique,
)
from app.core.pagination import PageMetaOut
from app.core.schemas import RequestModel
from app.modules.content.schemas import ContentFilters

Difficulty = Literal["easy", "moderate", "challenging", "strenuous"]
Season = Literal["spring", "summer", "autumn", "winter"]
Name = Annotated[str, plain_text(2, 80)]
Altitude = Annotated[int, Field(strict=True, ge=0, le=8849)]
Gallery = Annotated[list[ImageRefIn], Field(max_length=20)]

# ---- routes


class RouteDayIn(RequestModel):
    day: Annotated[int, Field(strict=True, ge=1, le=60)]
    title: Name
    description: Annotated[str, plain_block(0, 2000)]
    from_: Name = Field(alias="from")
    to: Name
    altitude_m: Altitude
    walking_hours: Annotated[float, Field(strict=True, ge=0, le=14, multiple_of=0.5)] | None
    distance_km: Annotated[float, Field(strict=True, ge=0, le=60)] | None
    stay: Literal["teahouse", "lodge", "hotel", "camp", "none"]
    meals: Annotated[list[Literal["breakfast", "lunch", "dinner"]], unique(0, 3)]
    # In Nepal: latitude, longitude.
    coords: tuple[
        Annotated[float, Field(strict=True, ge=26.3, le=30.5)],
        Annotated[float, Field(strict=True, ge=80, le=88.3)],
    ]


class RouteIn(RequestModel):
    slug: Slug
    name: Name
    destination_id: UUID
    summary: Annotated[str, plain_block(0, 300)] = ""
    distance_km: Annotated[float, Field(strict=True, ge=0, le=500)] | None = None
    days: Annotated[list[RouteDayIn], Field(min_length=1, max_length=60)]


class RouteUpdateIn(RouteIn):
    version: Version


class AdminRouteOut(AdminMetaOut):
    slug: str
    name: str
    destination_id: UUID
    summary: str
    distance_km: float | None
    days: list[RouteDayIn]
    duration_days: int


class AdminRoutePageOut(PageMetaOut):
    items: list[AdminRouteOut]


class RouteFilters(ContentFilters):
    sort: Literal["name", "-name", "updatedAt", "-updatedAt"] = "-updatedAt"
    destination_id: UUID | None = None


# ---- destinations


class DestinationIn(RequestModel):
    slug: Slug
    name: Name
    region_id: UUID
    summary: Annotated[str, plain_block(20, 300)]
    description: Annotated[str, rich_text(0, 10_000)] = ""
    difficulty: Difficulty
    typical_days: DaysRange
    max_altitude_m: Altitude
    best_seasons: Annotated[list[Season], unique(1, 4)]
    permits: Annotated[list[Name], Field(max_length=10)] = Field(default_factory=list)
    start_point: Name
    end_point: Name
    reference_route_id: UUID | None = None
    cover_image: ImageRefIn | None = None
    gallery: Gallery = Field(default_factory=list)
    popularity: Annotated[int, Field(strict=True, ge=0, le=1000)] = 0
    seo: SeoIn = Field(default_factory=SeoIn)


class DestinationUpdateIn(DestinationIn):
    version: Version


class AdminDestinationOut(AdminMetaOut):
    slug: str
    name: str
    region_id: UUID
    summary: str
    description: str
    difficulty: Difficulty
    typical_days: DaysRange
    max_altitude_m: int
    best_seasons: list[Season]
    permits: list[str]
    start_point: str
    end_point: str
    reference_route_id: UUID | None
    cover_image: ImageRefIn | None
    gallery: list[ImageRefIn]
    popularity: int
    seo: SeoIn
    from_price: MoneyOut | None
    package_count: int
    booking_count: int


class AdminDestinationPageOut(PageMetaOut):
    items: list[AdminDestinationOut]


class DestinationFilters(ContentFilters):
    sort: Literal["name", "-name", "updatedAt", "-updatedAt", "popularity", "-popularity"] = (
        "-updatedAt"
    )
    region_id: UUID | None = None
    difficulty: Difficulty | None = None
