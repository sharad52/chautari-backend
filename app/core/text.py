"""Searching what visitors type: any letter case, with or without accents."""

import re
import unicodedata
from typing import Any

from sqlalchemy import ColumnElement, func, literal_column

_MARKS = "[\u0300-\u036f]"


def fold(text: str) -> str:
    return re.sub(_MARKS, "", unicodedata.normalize("NFD", text)).lower()


def folded(*columns: Any) -> ColumnElement[str]:
    """The columns as one text, folded by the database as `fold` does it."""
    text = func.normalize(func.concat_ws(" ", *columns), literal_column("NFD"))
    return func.lower(func.regexp_replace(text, _MARKS, "", "g"))
