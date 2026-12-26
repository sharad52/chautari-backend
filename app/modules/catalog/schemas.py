"""Bodies of the catalogue endpoints, matching docs/api/openapi.yaml."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from app.core.content import AdminMetaOut
from app.core.dates import DateOnly
from app.core.fields import (
    Currency,
    DaysRange,
    GroupSize,
    ImageRefIn,
    MoneyOut,
    Phone,
    PriceIn,
    SeoIn,
    Slug,
    Version,
    plain_block,
    plain_text,
    rich_text,
    unique,
)
from app.core.pagination import PageMetaOut, PageParams, SearchText
from app.core.schemas import Email, RequestModel, ResponseModel, SparseModel
from app.modules.content.schemas import ContentFilters
from app.modules.media.schemas import PublicImageOut
from app.modules.site.schemas import RegionOut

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


# ---- guides

Availability = Literal["available", "limited", "unavailable"]
Language = Annotated[str, Field(pattern=r"^[a-z]{2}$")]


class GuideContactIn(SparseModel, RequestModel):
    phone: Phone | None = None
    email: Email | None = None


class GuideIn(RequestModel):
    slug: Slug
    name: Name
    photo: ImageRefIn | None = None
    bio: Annotated[str, plain_block(0, 2000)] = ""
    languages: Annotated[list[Language], unique(1, 10)]
    years_experience: Annotated[int, Field(strict=True, ge=0, le=60)]
    destination_ids: Annotated[list[UUID], unique(0, 50)] = Field(default_factory=list)
    availability: Availability
    availability_note: Annotated[str, plain_block(0, 200)] = ""
    licence_number: Annotated[str, plain_text(3, 40)] | None = None
    contact: GuideContactIn = Field(default_factory=GuideContactIn)


class GuideUpdateIn(GuideIn):
    version: Version


class AdminGuideOut(AdminMetaOut):
    slug: str
    name: str
    photo: ImageRefIn | None
    bio: str
    languages: list[str]
    years_experience: int
    destination_ids: list[UUID]
    availability: Availability
    availability_note: str
    licence_number: str | None
    contact: GuideContactIn


class AdminGuidePageOut(PageMetaOut):
    items: list[AdminGuideOut]


class GuideFilters(ContentFilters):
    sort: Literal["name", "-name", "updatedAt", "-updatedAt", "experience", "-experience"] = (
        "-updatedAt"
    )
    destination_id: UUID | None = None
    language: Language | None = None
    availability: Availability | None = None


# ---- packages

Line = Annotated[str, plain_text(2, 200)]


class PackageIn(RequestModel):
    slug: Slug
    title: Annotated[str, plain_text(5, 120)]
    destination_id: UUID
    route_id: UUID
    # The first is the lead guide.
    guide_ids: Annotated[list[UUID], unique(0, 5)] = Field(default_factory=list)
    duration_days: Annotated[int, Field(strict=True, ge=1, le=60)]
    price_per_person: PriceIn
    group_size: GroupSize
    included: Annotated[list[Line], Field(max_length=30)] = Field(default_factory=list)
    not_included: Annotated[list[Line], Field(max_length=30)] = Field(default_factory=list)
    cancellation_policy: Annotated[str, rich_text(0, 3000)] = ""
    cover_image: ImageRefIn | None = None
    seo: SeoIn = Field(default_factory=SeoIn)


class PackageUpdateIn(PackageIn):
    version: Version


class AdminPackageOut(AdminMetaOut):
    slug: str
    title: str
    destination_id: UUID
    route_id: UUID
    guide_ids: list[UUID]
    duration_days: int
    price_per_person: MoneyOut
    group_size: GroupSize
    included: list[str]
    not_included: list[str]
    cancellation_policy: str
    cover_image: ImageRefIn | None
    seo: SeoIn
    next_departure_date: date | None
    booking_count: int


class AdminPackagePageOut(PageMetaOut):
    items: list[AdminPackageOut]


class PackageFilters(ContentFilters):
    sort: Literal[
        "title",
        "-title",
        "updatedAt",
        "-updatedAt",
        "duration",
        "-duration",
        "price",
        "-price",
    ] = "-updatedAt"
    destination_id: UUID | None = None
    guide_id: UUID | None = None


# ---- departures

DepartureStatus = Literal["open", "closed", "cancelled"]


class DepartureIn(RequestModel):
    start_date: DateOnly
    seats_total: Annotated[int, Field(strict=True, ge=1, le=30)]
    status: DepartureStatus = "open"


class DepartureUpdateIn(DepartureIn):
    version: Version


class AdminDepartureOut(ResponseModel):
    id: UUID
    package_id: UUID
    start_date: date
    seats_total: int
    seats_held: int
    seats_booked: int
    seats_left: int
    status: DepartureStatus
    version: int


# ---- as visitors see it: only the fields listed here ever leave (AC-05, AC-06)


class PublicDepartureOut(ResponseModel):
    id: UUID
    package_id: UUID
    start_date: date
    seats_total: int
    seats_left: int
    # A closed date shows as sold out.
    status: Literal["open", "sold_out", "cancelled"]


class PublicDestinationOut(ResponseModel):
    id: UUID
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
    # The days of the reference route.
    route: list[RouteDayIn]
    cover_image: PublicImageOut | None
    gallery: list[PublicImageOut]
    from_price: MoneyOut | None
    popularity: int
    seo: SeoIn


class PublicGuideOut(ResponseModel):
    """Without the licence number and contact, which are for the admin."""

    id: UUID
    slug: str
    name: str
    photo: PublicImageOut | None
    bio: str
    languages: list[str]
    years_experience: int
    destination_ids: list[UUID]
    availability: Availability
    availability_note: str


class PublicPackageOut(ResponseModel):
    id: UUID
    slug: str
    title: str
    destination_id: UUID
    route_id: UUID
    guide_ids: list[UUID]
    duration_days: int
    price_per_person: MoneyOut
    group_size: GroupSize
    included: list[str]
    not_included: list[str]
    cancellation_policy: str
    itinerary: list[RouteDayIn]
    cover_image: PublicImageOut | None
    seo: SeoIn
    guides: list[PublicGuideOut]


class PublicPackageSummaryOut(PublicPackageOut):
    next_departure: PublicDepartureOut | None


class PublicPackageDetailOut(PublicPackageOut):
    destination: PublicDestinationOut
    region: RegionOut
    departures: list[PublicDepartureOut]


class PublicDestinationDetailOut(PublicDestinationOut):
    region: RegionOut
    packages: list[PublicPackageSummaryOut]
    guides: list[PublicGuideOut]


class PublicGuideDetailOut(PublicGuideOut):
    destinations: list[PublicDestinationOut]
    packages: list[PublicPackageSummaryOut]


class PublicDestinationPageOut(PageMetaOut):
    items: list[PublicDestinationOut]


class PublicPackagePageOut(PageMetaOut):
    items: list[PublicPackageSummaryOut]


class PublicGuidePageOut(PageMetaOut):
    items: list[PublicGuideOut]


TripDays = Annotated[int, Field(ge=1, le=60)]


class PublicDestinationQuery(PageParams):
    q: SearchText | None = None
    sort: Literal["popular", "price-asc", "price-desc", "days-asc", "days-desc", "name"] = "popular"
    region: Slug | None = None
    difficulty: Difficulty | None = None
    min_days: TripDays | None = None
    max_days: TripDays | None = None
    # In minor units, as the frontend sends it, and only compared with prices in `currency`.
    budget_max: Annotated[int, Field(ge=1)] | None = None
    currency: Currency = "USD"


class PublicPackageQuery(PageParams):
    q: SearchText | None = None
    # The contract says "next-departure", the frontend sends "departure".
    sort: Literal["next-departure", "departure", "price-asc", "price-desc", "days-asc", "title"] = (
        "next-departure"
    )
    destination: Slug | None = None
    region: Slug | None = None


class PublicGuideQuery(PageParams):
    q: SearchText | None = None
    sort: Literal["name", "-yearsExperience"] = "name"
    destination: Slug | None = None
    language: Language | None = None
