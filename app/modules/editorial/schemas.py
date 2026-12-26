"""Bodies for pages, FAQs and testimonials, matching docs/api/openapi.yaml."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, Field, field_validator
from pydantic_core import PydanticCustomError

from app.core.content import AdminMetaOut
from app.core.dates import DateOnly
from app.core.fields import (
    ImageRefIn,
    SeoIn,
    Slug,
    Version,
    plain_block,
    plain_text,
    rich_text,
)
from app.core.pagination import PageMetaOut, PageParams
from app.core.schemas import RequestModel, ResponseModel
from app.modules.content.schemas import AddressOut, ContentFilters
from app.modules.media.schemas import PublicImageOut

# ---- pages

# Addresses of the site itself: the frontend's `reservedPageSlugs`.
RESERVED_SLUGS = frozenset(
    {
        "account",
        "admin",
        "api",
        "apple-icon",
        "auth",
        "booking",
        "bookings",
        "contact",
        "destinations",
        "faqs",
        "favicon",
        "forgot-password",
        "guides",
        "icon",
        "login",
        "manifest",
        "mock-media",
        "opengraph-image",
        "packages",
        "payments",
        "reset-password",
        "robots",
        "signup",
        "sitemap",
        "verify-email",
        "when-to-go",
    }
)


def _not_reserved(slug: str) -> str:
    if slug in RESERVED_SLUGS:
        raise PydanticCustomError("reserved", "This address is used by the site.")
    return slug


class PageIn(RequestModel):
    slug: Annotated[Slug, AfterValidator(_not_reserved)]
    title: Annotated[str, plain_text(2, 120)]
    summary: Annotated[str, plain_block(0, 300)] = ""
    body: Annotated[str, rich_text(1, 20_000)]
    seo: SeoIn = Field(default_factory=SeoIn)


class PageUpdateIn(PageIn):
    version: Version


class AdminPageOut(AdminMetaOut):
    slug: str
    title: str
    summary: str
    body: str
    seo: SeoIn


class AdminPagePageOut(PageMetaOut):
    items: list[AdminPageOut]


class PageFilters(ContentFilters):
    sort: Literal["title", "-title", "updatedAt", "-updatedAt"] = "-updatedAt"


# ---- FAQs

FaqCategory = Literal["booking", "payment", "trekking", "safety", "other"]


class GeneralScope(RequestModel):
    type: Literal["general"]


class DestinationScope(RequestModel):
    type: Literal["destination"]
    destination_id: UUID


class PackageScope(RequestModel):
    type: Literal["package"]
    package_id: UUID


FaqScope = Annotated[GeneralScope | DestinationScope | PackageScope, Field(discriminator="type")]


class FaqIn(RequestModel):
    question: Annotated[str, plain_text(5, 200)]
    answer: Annotated[str, rich_text(5, 3000)]
    scope: FaqScope
    category: FaqCategory
    position: Annotated[int, Field(strict=True, ge=0, le=999)] = 0


class FaqUpdateIn(FaqIn):
    version: Version


class AdminFaqOut(AdminMetaOut):
    question: str
    answer: str
    scope: FaqScope
    category: FaqCategory
    position: int


class AdminFaqPageOut(PageMetaOut):
    items: list[AdminFaqOut]


class FaqFilters(ContentFilters):
    sort: Literal["position", "-position", "updatedAt", "-updatedAt"] = "position"
    category: FaqCategory | None = None
    scope: Literal["general", "destination", "package"] | None = None


class FaqPlaceIn(RequestModel):
    id: UUID
    version: Version


class FaqOrderIn(RequestModel):
    items: Annotated[list[FaqPlaceIn], Field(min_length=1, max_length=500)]

    @field_validator("items")
    @classmethod
    def _each_once(cls, value: list[FaqPlaceIn]) -> list[FaqPlaceIn]:
        if len({item.id for item in value}) != len(value):
            raise PydanticCustomError("duplicate", "Each FAQ appears once.")
        return value


# ---- testimonials


class ConsentIn(RequestModel):
    given_at: DateOnly
    method: Literal["email", "form", "written"]


class TestimonialIn(RequestModel):
    author_name: Annotated[str, plain_text(2, 60)]
    author_country: Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
    quote: Annotated[str, plain_block(20, 1000)]
    rating: Annotated[int, Field(strict=True, ge=1, le=5)] | None = None
    trip_month: Annotated[str, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")]
    destination_id: UUID | None = None
    package_id: UUID | None = None
    photo: ImageRefIn | None = None
    # Required to publish (CI-08).
    consent: ConsentIn | None = None


class TestimonialUpdateIn(TestimonialIn):
    version: Version


class AdminTestimonialOut(AdminMetaOut):
    author_name: str
    author_country: str
    quote: str
    rating: int | None
    trip_month: str
    destination_id: UUID | None
    package_id: UUID | None
    photo: ImageRefIn | None
    consent: ConsentIn | None


class AdminTestimonialPageOut(PageMetaOut):
    items: list[AdminTestimonialOut]


class TestimonialFilters(ContentFilters):
    sort: Literal["tripMonth", "-tripMonth", "updatedAt", "-updatedAt"] = "-updatedAt"
    destination_id: UUID | None = None


# ---- as visitors see it


class PublicPageOut(ResponseModel):
    slug: str
    title: str
    summary: str
    body: str
    seo: SeoIn
    updated_at: datetime


class PublicFaqOut(ResponseModel):
    id: UUID
    question: str
    answer: str
    category: FaqCategory


class PublicFaqQuery(RequestModel):
    scope: Literal["general", "destination", "package"] = "general"
    # Of the destination or package.
    slug: Slug | None = None


class PublicTestimonialOut(ResponseModel):
    id: UUID
    author_name: str
    author_country: str
    quote: str
    rating: int | None
    trip_month: str
    destination_slug: str | None
    photo: PublicImageOut | None


class PublicTestimonialPageOut(PageMetaOut):
    items: list[PublicTestimonialOut]


class PublicTestimonialQuery(PageParams):
    destination: Slug | None = None


class SitemapOut(ResponseModel):
    destinations: list[AddressOut]
    packages: list[AddressOut]
    guides: list[AddressOut]
    pages: list[AddressOut]
