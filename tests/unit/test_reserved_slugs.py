"""A page must not take an address of the site itself."""

import re
from pathlib import Path

import pytest

from app.modules.editorial.schemas import RESERVED_SLUGS

FRONTEND = Path(__file__).parents[3] / "chautari-frontend/src/lib/schemas/content.ts"


@pytest.mark.skipif(not FRONTEND.exists(), reason="the frontend is not next to this repository")
def test_the_list_is_the_one_of_the_frontend() -> None:
    source = FRONTEND.read_text(encoding="utf-8")
    listed = source.split("reservedPageSlugs = new Set([", 1)[1].split("])", 1)[0]
    assert set(re.findall(r"'([^']+)'", listed)) == RESERVED_SLUGS
