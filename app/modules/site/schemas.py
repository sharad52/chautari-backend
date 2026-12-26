"""Bodies for site settings and the homepage, matching docs/api/openapi.yaml."""

from datetime import datetime
from typing import Annotated, Any, Literal, get_args
from uuid import UUID

from pydantic import Field, field_validator
from pydantic_core import PydanticCustomError

from app.core.fields import (
    HttpsUrl,
    ImageRefIn,
    InternalPath,
    Phone,
    SafeUrl,
    Slug,
    Version,
    plain_block,
    plain_text,
)
from app.core.schemas import Email, RequestModel, ResponseModel, SparseModel
from app.modules.media.schemas import PublicImageOut

# ---- settings


class LinkIn(RequestModel):
    label: Annotated[str, plain_text(2, 30)]
    href: SafeUrl


class DefaultSeoIn(SparseModel, RequestModel):
    title: Annotated[str, plain_text(2, 60)]
    description: Annotated[str, plain_text(50, 160)]
    og_image_id: UUID | None = None


class ContactIn(SparseModel, RequestModel):
    email: Email | None = None
    phone: Phone | None = None
    whatsapp: Phone | None = None
    address: Annotated[str, plain_block(0, 200)] | None = None
    hours: Annotated[str, plain_block(0, 120)] | None = None


class SocialIn(SparseModel, RequestModel):
    facebook: HttpsUrl | None = None
    instagram: HttpsUrl | None = None
    youtube: HttpsUrl | None = None
    tiktok: HttpsUrl | None = None
    x: HttpsUrl | None = None
    tripadvisor: HttpsUrl | None = None


class EmergencyNumberIn(RequestModel):
    label: Annotated[str, plain_text(2, 40)]
    number: Annotated[str, Field(pattern=r"^[0-9]{2,15}$")]


class RegionIn(RequestModel):
    id: UUID
    slug: Slug
    name: Annotated[str, plain_text(2, 60)]
    summary: Annotated[str, plain_block(0, 300)]
    position: Annotated[int, Field(strict=True, ge=0, le=999)]


class RegionOut(ResponseModel):
    id: UUID
    slug: str
    name: str
    summary: str
    position: int


class PageVideoIn(RequestModel):
    """Only the YouTube id is stored, never a link."""

    youtube_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{11}$")]
    title: Annotated[str, plain_text(2, 80)]


class PageVideosIn(SparseModel, RequestModel):
    destinations: PageVideoIn | None = None
    packages: PageVideoIn | None = None
    when_to_go: PageVideoIn | None = None
    guides: PageVideoIn | None = None
    contact: PageVideoIn | None = None


class SiteSettingsFields(RequestModel):
    site_name: Annotated[str, plain_text(2, 60)]
    tagline: Annotated[str, plain_text(0, 120)] = ""
    logo: ImageRefIn | None = None
    default_seo: DefaultSeoIn
    contact: ContactIn
    social: SocialIn
    nav_links: Annotated[list[LinkIn], Field(max_length=8)]
    footer_links: Annotated[list[LinkIn], Field(max_length=12)]
    footer_about: Annotated[str, plain_block(0, 300)] = ""
    emergency_numbers: Annotated[list[EmergencyNumberIn], Field(max_length=6)]
    regions: Annotated[list[RegionIn], Field(min_length=1, max_length=20)]
    notice: Annotated[str, plain_block(0, 200)] | None = None
    page_videos: PageVideosIn = Field(default_factory=PageVideosIn)


class SiteSettingsIn(SiteSettingsFields):
    """The whole settings: what is left out is emptied."""

    version: Version


class SettingsCommonOut(ResponseModel):
    site_name: str
    tagline: str
    contact: ContactIn
    social: SocialIn
    nav_links: list[LinkIn]
    footer_links: list[LinkIn]
    footer_about: str
    emergency_numbers: list[EmergencyNumberIn]
    notice: str | None
    page_videos: PageVideosIn


class AdminSiteSettingsOut(SettingsCommonOut):
    logo: ImageRefIn | None
    default_seo: DefaultSeoIn
    regions: list[RegionOut]
    version: int
    updated_at: datetime
    updated_by: UUID | None


class PublicSeoOut(ResponseModel):
    title: str
    description: str
    og_image: PublicImageOut | None


class PublicSiteSettingsOut(SettingsCommonOut):
    logo: PublicImageOut | None
    default_seo: PublicSeoOut


# ---- homepage

SectionType = Literal[
    "hero",
    "nextDepartures",
    "valueProps",
    "popularDestinations",
    "regions",
    "howItWorks",
    "guidesCta",
    "testimonials",
    "faq",
]
SECTION_TYPES: tuple[SectionType, ...] = get_args(SectionType)

SectionTitle = Annotated[str, plain_text(2, 80)]
SectionLead = Annotated[str, plain_block(0, 200)]


class TitleBodyIn(RequestModel):
    title: Annotated[str, plain_text(2, 60)]
    body: Annotated[str, plain_block(0, 300)]


class SearchIn(RequestModel):
    label: Annotated[str, plain_text(2, 30)]
    href: InternalPath


class HeroData(RequestModel):
    eyebrow: Annotated[str, plain_text(0, 40)] = ""
    title: Annotated[str, plain_text(5, 80)]
    lead: SectionLead = ""
    image: ImageRefIn
    search_placeholder: Annotated[str, plain_text(0, 60)] = ""
    popular_searches: Annotated[list[SearchIn], Field(max_length=6)]


class NextDeparturesData(RequestModel):
    title: SectionTitle
    lead: SectionLead = ""
    limit: Annotated[int, Field(strict=True, ge=1, le=12)]


class ValuePropsData(RequestModel):
    title: SectionTitle
    items: Annotated[list[TitleBodyIn], Field(min_length=1, max_length=6)]


class PopularDestinationsData(RequestModel):
    title: SectionTitle
    lead: SectionLead = ""
    destination_ids: Annotated[list[UUID], Field(max_length=12)]


class RegionsData(RequestModel):
    title: SectionTitle
    lead: SectionLead = ""


class HowItWorksData(RequestModel):
    title: SectionTitle
    steps: Annotated[list[TitleBodyIn], Field(min_length=2, max_length=6)]


class GuidesCtaData(RequestModel):
    title: SectionTitle
    body: Annotated[str, plain_block(0, 300)]
    points: Annotated[list[Annotated[str, plain_text(2, 60)]], Field(max_length=5)]
    cta_label: Annotated[str, plain_text(2, 30)]


class TestimonialsData(RequestModel):
    title: SectionTitle
    testimonial_ids: Annotated[list[UUID], Field(max_length=12)]


class FaqData(RequestModel):
    title: SectionTitle
    faq_ids: Annotated[list[UUID], Field(max_length=20)]


SECTION_DATA: dict[str, type[RequestModel]] = {
    "hero": HeroData,
    "nextDepartures": NextDeparturesData,
    "valueProps": ValuePropsData,
    "popularDestinations": PopularDestinationsData,
    "regions": RegionsData,
    "howItWorks": HowItWorksData,
    "guidesCta": GuidesCtaData,
    "testimonials": TestimonialsData,
    "faq": FaqData,
}


class SectionUpdateIn(RequestModel):
    version: Version
    # Checked against the section type's own schema by the service.
    data: dict[str, Any]


class SectionPlaceIn(RequestModel):
    type: SectionType
    visible: Annotated[bool, Field(strict=True)]
    version: Version


class HomepageOrderIn(RequestModel):
    sections: Annotated[list[SectionPlaceIn], Field(min_length=9, max_length=9)]

    @field_validator("sections")
    @classmethod
    def _each_once_and_hero_first(cls, value: list[SectionPlaceIn]) -> list[SectionPlaceIn]:
        if len({place.type for place in value}) != len(value):
            raise PydanticCustomError("duplicate", "Each section appears once.")
        if value[0].type != "hero" or not value[0].visible:
            raise PydanticCustomError("hero_first", "The hero stays first and visible.")
        return value


class HomepageStart(RequestModel):
    """One section of the starting homepage (`chautari site:init` and the seed)."""

    type: SectionType
    data: dict[str, Any]
    position: int
    visible: bool


class AdminSectionOut(ResponseModel):
    type: SectionType
    position: int
    visible: bool
    data: dict[str, Any]
    version: int
    updated_at: datetime
    updated_by: UUID | None


class PublicSectionOut(ResponseModel):
    type: SectionType
    position: int
    data: dict[str, Any]
