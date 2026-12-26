"""Field types for content: slugs, text, links, prices (CI-01, CI-04, CI-05, CI-06).

They mirror src/lib/schemas/common.ts in the frontend. What it refuses is refused here
too, because a check in the browser or the Next.js server protects nothing.
"""

import re
import unicodedata
from collections.abc import Iterator
from typing import Annotated, Any, Literal
from urllib.parse import unquote, urlsplit
from uuid import UUID

from annotated_types import GroupedMetadata
from pydantic import (
    AfterValidator,
    BeforeValidator,
    Field,
    StringConstraints,
    ValidationInfo,
    field_validator,
)

from app.core.schemas import BIDI_CONTROLS, RequestModel, ResponseModel, SparseModel, plain_line

_HTML = re.compile(r"<[a-zA-Z/!?]")
_BAD_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_MAILTO = re.compile(r"mailto:[^\s@]+@[^\s@]+", re.IGNORECASE)
# `&sol;` and `&#x2F;` are a slash to a Markdown renderer.
_ENTITY = re.compile(r"&(?:#|[a-zA-Z][a-zA-Z0-9]*;)")
_LINK_TARGET = re.compile(r"\]\(\s*([^)\s]*)")
# The start of a line, also inside a list.
_START = r"^[ \t]*(?:(?:[-*+]|[0-9]{1,9}[.)])[ \t]+)*"
_LIST = r"^[ \t]*(?:(?:[-*+]|[0-9]{1,9}[.)])[ \t]+)+"
_NOT_ALLOWED_IN_RICH_TEXT = (
    (_HTML, "HTML is not allowed."),
    (re.compile(r"!\["), "Images are not allowed in text; use the image fields."),
    (re.compile(r"`|" + _START + "~~~", re.MULTILINE), "Code is not allowed."),
    (re.compile(r"~~"), "Struck-out text is not allowed."),
    (re.compile(_START + r"(?:#(?!#)|#{4,})", re.MULTILINE), "Use ## or ### for headings."),
    (re.compile(_LIST + r"#", re.MULTILINE), "Headings are not allowed in lists."),
    (re.compile(r"^[ \t]*(?:=+|-{3,})[ \t]*$", re.MULTILINE), "Use ## or ### for headings."),
    (re.compile(_START + r">", re.MULTILINE), "Quotes are not allowed."),
    (re.compile(r"^[ \t]*\|", re.MULTILINE), "Tables are not allowed."),
    (re.compile(r"\]:"), "Write links as [text](address)."),
)


def _has_control_or_space(value: str) -> bool:
    return any(char.isspace() or unicodedata.category(char) in {"Cc", "Cs"} for char in value)


def is_internal_path(value: str) -> bool:
    """A path on this site: one leading slash, no backslash, no white space, also once
    percent-decoded."""
    if _BAD_ESCAPE.search(value):
        return False
    try:
        decoded = unquote(value, errors="strict")
    except UnicodeDecodeError:
        return False
    return all(
        text.startswith("/")
        and not text.startswith("//")
        and "\\" not in text
        and not _has_control_or_space(text)
        for text in (value, decoded)
    )


def is_https_url(value: str) -> bool:
    """An absolute https address without a user name or password."""
    if not value.startswith("https://") or "\\" in value or _has_control_or_space(value):
        return False
    try:
        parts = urlsplit(value)
        _ = parts.port  # raises for a port that is no number
    except ValueError:
        return False
    return bool(parts.hostname) and parts.username is None and parts.password is None


class Rules(GroupedMetadata):
    """Several rules used as one: `Annotated[str, plain_text(2, 80)]`."""

    def __init__(self, *rules: Any) -> None:
        self._rules = rules

    def __iter__(self) -> Iterator[Any]:
        return iter(self._rules)


def _refuse_unless(check: Any, message: str) -> AfterValidator:
    def validate(value: str) -> str:
        if not check(value):
            raise ValueError(message)
        return value

    return AfterValidator(validate)


def _check_block(value: str) -> str:
    for char in value:
        if char in BIDI_CONTROLS or (
            char not in "\n\t" and unicodedata.category(char) in {"Cc", "Cs"}
        ):
            msg = "Control characters are not allowed."
            raise ValueError(msg)
    return value


def _check_no_html(value: str) -> str:
    if _HTML.search(value):
        msg = "HTML is not allowed."
        raise ValueError(msg)
    return value


def _check_rich_text(value: str) -> str:
    for pattern, message in _NOT_ALLOWED_IN_RICH_TEXT:
        if pattern.search(value):
            raise ValueError(message)
    for target in _LINK_TARGET.findall(value):
        if _ENTITY.search(target) or not (
            is_https_url(target) or is_internal_path(target) or _MAILTO.fullmatch(target)
        ):
            msg = "Links must be https://, mailto: or a path on this site."
            raise ValueError(msg)
    return value


def _unix_lines(value: object) -> object:
    if isinstance(value, str):
        return value.replace("\r\n", "\n").replace("\r", "\n")
    return value


def plain_text(minimum: int, maximum: int) -> Rules:
    """One line without HTML tags, trimmed."""
    return Rules(
        StringConstraints(strip_whitespace=True, min_length=minimum, max_length=maximum),
        plain_line(min(minimum, 1)),
        AfterValidator(_check_no_html),
    )


def plain_block(minimum: int, maximum: int) -> Rules:
    """Text that may have several lines, without HTML tags, trimmed."""
    return Rules(
        BeforeValidator(_unix_lines),
        StringConstraints(strip_whitespace=True, min_length=minimum, max_length=maximum),
        AfterValidator(_check_block),
        AfterValidator(_check_no_html),
    )


def _drop_controls(value: object) -> object:
    if not isinstance(value, str):
        return value
    return "".join(
        char
        for char in value
        if char in "\n\t"
        or not (char in BIDI_CONTROLS or unicodedata.category(char) in {"Cc", "Cs"})
    )


def free_text(maximum: int) -> Rules:
    """What a visitor writes to us, trimmed. Invisible characters that come along when
    people paste are dropped, not refused. Nothing may ever show it as HTML."""
    return Rules(
        BeforeValidator(_drop_controls),
        BeforeValidator(_unix_lines),
        StringConstraints(strip_whitespace=True, max_length=maximum),
    )


def rich_text(minimum: int, maximum: int) -> Rules:
    """The restricted Markdown. Anything outside it is refused, not stripped."""
    return Rules(
        BeforeValidator(_unix_lines),
        StringConstraints(min_length=minimum, max_length=maximum),
        AfterValidator(_check_block),
        AfterValidator(_check_rich_text),
    )


def unique(minimum: int, maximum: int) -> Rules:
    """A list of `minimum` to `maximum` items, none of them twice."""

    def check(values: list[Any]) -> list[Any]:
        if any(value in values[:index] for index, value in enumerate(values)):
            msg = "No duplicates."
            raise ValueError(msg)
        return values

    return Rules(Field(min_length=minimum, max_length=maximum), AfterValidator(check))


Slug = Annotated[str, Field(min_length=3, max_length=80, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")]
InternalPath = Annotated[
    str, Field(max_length=300), _refuse_unless(is_internal_path, "Must be a path on this site.")
]
HttpsUrl = Annotated[
    str, Field(max_length=500), _refuse_unless(is_https_url, "Must be an https:// address.")
]
SafeUrl = Annotated[
    str,
    Field(max_length=500),
    _refuse_unless(
        lambda value: is_internal_path(value) or is_https_url(value),
        "Must be https:// or a path on this site.",
    ),
]
Phone = Annotated[str, Field(pattern=r"^\+[1-9][0-9]{6,14}$")]
StrictInt = Annotated[int, Field(strict=True)]
Version = Annotated[int, Field(strict=True, ge=1)]
Currency = Literal["NPR", "USD"]


class IntRange(RequestModel):
    """`{min, max}` with min <= max; the fault is reported on `max`."""

    min: int
    max: int

    @field_validator("max")
    @classmethod
    def _ordered(cls, value: int, info: ValidationInfo) -> int:
        if "min" in info.data and value < info.data["min"]:
            msg = "Must be at least the minimum."
            raise ValueError(msg)
        return value


class DaysRange(IntRange):
    min: Annotated[int, Field(strict=True, ge=1, le=60)]
    max: Annotated[int, Field(strict=True, ge=1, le=60)]


class GroupSize(IntRange):
    min: Annotated[int, Field(strict=True, ge=1, le=30)]
    max: Annotated[int, Field(strict=True, ge=1, le=30)]


class PriceIn(RequestModel):
    amount: Annotated[int, Field(strict=True, ge=1, le=100_000_000)]
    currency: Currency


class MoneyOut(ResponseModel):
    amount: int
    currency: Currency


class ImageRefIn(RequestModel):
    media_id: UUID
    alt: Annotated[str, plain_text(5, 200)]


class SeoIn(SparseModel, RequestModel):
    title: Annotated[str, plain_text(0, 60)] | None = None
    description: Annotated[str, plain_text(0, 160)] | None = None
    og_image_id: UUID | None = None


class VersionIn(RequestModel):
    """The body of publish, unpublish and archive."""

    version: Version
