"""Numbered pages for lists (AC-08). A list's query parameters subclass `PageParams` and
add their filters; its response subclasses `PageMetaOut` and adds `items`."""

from collections.abc import Mapping, Sequence
from typing import Annotated, Any

from pydantic import Field
from sqlalchemy import ColumnElement, and_, or_
from sqlalchemy.orm import InstrumentedAttribute

from app.core.schemas import RequestModel, ResponseModel, plain_line

SearchText = Annotated[str, Field(min_length=1, max_length=100), plain_line(1)]


_LARGEST_OFFSET = 2**31 - 1


class PageParams(RequestModel):
    """Unknown names are refused: a misspelt filter must not show the whole list."""

    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)

    @property
    def offset(self) -> int:
        """A page further away than the database can count to is as empty as any other."""
        return min((self.page - 1) * self.page_size, _LARGEST_OFFSET)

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


def has_words(q: str, *columns: InstrumentedAttribute[Any]) -> ColumnElement[bool]:
    """Every word of `q` is somewhere in one of the columns, in any letter case. What the
    admin typed is never a pattern: % and _ are ordinary characters."""
    words = (
        or_(*(column.icontains(word, autoescape=True) for column in columns)) for word in q.split()
    )
    return and_(*words)


def ordering(sort: str, columns: Mapping[str, Sequence[Any]]) -> list[ColumnElement[Any]]:
    """What to order by. A minus in front of the name turns the order round. Add the id as
    the last one, so that pages never overlap."""
    down = sort.startswith("-")
    chosen = columns[sort.removeprefix("-")]
    return [column.desc() if down else column.asc() for column in chosen]
