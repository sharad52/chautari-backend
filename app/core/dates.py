"""Dates of the business are dates in Nepal."""

import re
from datetime import date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import BeforeValidator

NEPAL = ZoneInfo("Asia/Kathmandu")


def nepal_date(moment: datetime) -> date:
    return moment.astimezone(NEPAL).date()


def _written_out(value: object) -> object:
    """Pydantic would also take a number of seconds or a date with a time."""
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return value
    msg = "Use a date such as 2027-03-01."
    raise ValueError(msg)


DateOnly = Annotated[date, BeforeValidator(_written_out)]
