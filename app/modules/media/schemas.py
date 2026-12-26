"""Bodies for /admin/media, matching docs/api/openapi.yaml."""

from datetime import datetime
from typing import Annotated, Literal, NotRequired, TypedDict
from uuid import UUID

from pydantic import Field

from app.core.fields import HttpsUrl, Version, plain_text
from app.core.pagination import PageMetaOut, PageParams, SearchText
from app.core.schemas import RequestModel, ResponseModel

DefaultAlt = Annotated[str, plain_text(0, 200)]


# Stored and sent as it is; a missing link is left out, never null.
class CreditOut(TypedDict):
    author: str
    license: str
    licenseUrl: NotRequired[str]
    sourceUrl: NotRequired[str]


class MediaFilters(PageParams):
    q: SearchText | None = None
    sort: Literal["createdAt", "-createdAt", "filename", "-filename"] = "-createdAt"
    unused: bool = False


class UploadFormIn(RequestModel):
    """The form's text fields; the file is read apart from them."""

    default_alt: DefaultAlt = ""


class CreditIn(RequestModel):
    author: Annotated[str, plain_text(1, 100)]
    license: Annotated[str, plain_text(1, 60)]
    license_url: HttpsUrl | None = None
    source_url: HttpsUrl | None = None


class MediaUpdateIn(RequestModel):
    """A field left out stays as it is; `credit: null` removes the credit."""

    version: Version
    default_alt: DefaultAlt = ""
    credit: CreditIn | None = None


class MediaUseOut(ResponseModel):
    type: Annotated[str, Field(validation_alias="entity_type")]
    id: Annotated[str, Field(validation_alias="entity_id")]
    title: str


class MediaOut(ResponseModel):
    id: UUID
    filename: str
    mime_type: str
    bytes: int
    width: int
    height: int
    url: str
    blur_data_url: str | None
    default_alt: str
    credit: CreditOut | None
    used_by: list[MediaUseOut]
    created_at: datetime
    version: int


class MediaPageOut(PageMetaOut):
    items: list[MediaOut]


class PublicImageOut(ResponseModel):
    url: str
    alt: str
    width: int
    height: int
    blur_data_url: str | None
    credit: CreditOut | None
