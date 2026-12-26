"""Queries and bodies every content type has."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from app.core.content import ContentStatus
from app.core.pagination import PageParams, SearchText
from app.core.schemas import ResponseModel


class ContentFilters(PageParams):
    """A subclass adds `sort` and its own filters."""

    q: SearchText | None = None
    status: ContentStatus | None = None


def stored(value: Any) -> Any:
    """A checked field as it goes into its column: nested models become JSON."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", by_alias=True)
    if isinstance(value, Sequence) and not isinstance(value, str):
        return [stored(item) for item in value]
    return value


class AddressOut(ResponseModel):
    """One line of the sitemap."""

    slug: str
    updated_at: datetime
