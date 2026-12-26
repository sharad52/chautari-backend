"""Numbered pages for lists (AC-08). A list's query parameters subclass `PageParams` and
add their filters; its response subclasses `PageMetaOut` and adds `items`."""

from typing import Annotated, Any

from pydantic import Field

from app.core.schemas import RequestModel, ResponseModel, plain_line

SearchText = Annotated[str, Field(min_length=1, max_length=100), plain_line(1)]


class PageParams(RequestModel):
    """Unknown names are refused: a misspelt filter must not show the whole list."""

    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size

    def meta(self, total: int) -> dict[str, Any]:
        """The fields of `PageMetaOut`."""
        return {
            "page": self.page,
            "page_size": self.page_size,
            "total": total,
            "total_pages": -(-total // self.page_size),
        }


class PageMetaOut(ResponseModel):
    page: int
    page_size: int
    total: int
    total_pages: int
