"""The field types content uses (CI-01, CI-04, CI-05, CI-06). The accepted and refused
values are those of the frontend's src/lib/schemas/common.ts, and a few stricter ones."""

from typing import Annotated, Any

import pytest
from pydantic import TypeAdapter, ValidationError

from app.core import fields

LONG = "x" * 501


def accepts(kind: Any, value: Any) -> bool:
    try:
        TypeAdapter(kind).validate_python(value)
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize("path", ["/", "/destinations?region=everest", "/a#b", "/caf%C3%A9"])
def test_paths_on_this_site_are_accepted(path: str) -> None:
    assert accepts(fields.InternalPath, path)
    assert accepts(fields.SafeUrl, path)
    assert not accepts(fields.HttpsUrl, path)


@pytest.mark.parametrize("url", ["https://example.com", "https://example.com:8443/a?b=c#d"])
def test_https_addresses_are_accepted(url: str) -> None:
    assert accepts(fields.HttpsUrl, url)
    assert accepts(fields.SafeUrl, url)
    assert not accepts(fields.InternalPath, url)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "example.com",
        "//evil.example",
        "/\\evil.example",
        "/%2Fevil.example",
        "/%5Cevil.example",
        "/a\tb",
        "/a b",
        "/%0a",
        "/%zz",
        "/%ff",
        "http://example.com",
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        "java\nscript:alert(1)",
        "&#106;avascript:alert(1)",
        "data:text/html,x",
        "vbscript:x",
        "mailto:a@example.com",
        "https://",
        "https:///x",
        "https://user:pw@example.com",
        "https://good.example\\@evil.example",
        "https://[::1",
        "https://example.com:port",
        "https://example.com/\u2028",
        f"https://example.com/{LONG}",
        f"/{LONG}",
    ],
)
def test_every_other_address_is_refused(url: str) -> None:
    for kind in (fields.HttpsUrl, fields.InternalPath, fields.SafeUrl):
        assert not accepts(kind, url)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Two lines\nand a paragraph.\n\nAnother.",
        "## Heading\n### Smaller\n- one\n* two\n1. three\n**bold** and *italic*",
        "[Packages](/packages) [Web](https://example.com/a) [Mail](mailto:hello@example.com)",
        "Height 5 < 6 and 7 > 3, 50% off, #1 choice, a_b, नमस्ते",
    ],
)
def test_the_allowed_markdown_is_accepted(text: str) -> None:
    assert accepts(Annotated[str, fields.rich_text(0, 1000)], text)


@pytest.mark.parametrize(
    "text",
    [
        "<b>bold</b>",
        "</p>",
        "<!-- x -->",
        "<https://example.com>",
        "![photo](https://example.com/a.jpg)",
        "```\ncode\n```",
        "text\n~~~",
        "# Title",
        "#### Deep",
        "> quote",
        "- > quote",
        "- # Title",
        "1. ## Title",
        "Title\n===",
        "Title\n---",
        "use `code`",
        "| a | b |\n| --- | --- |",
        "~~gone~~",
        "- [x]: javascript:alert(1)",
        "[a\\]b]: javascript:alert(1)",
        "[x](/&#x2F;evil.example)",
        "[x](/&sol;evil.example)",
        "[x]: javascript:alert(1)",
        "[x](javascript:alert(1))",
        "[x]( javascript:alert(1))",
        "[x](data:text/html,a)",
        "[x](vbscript:a)",
        "[x](//evil.example)",
        "[x](http://example.com)",
        "[x](&#106;avascript:alert(1))",
        "[a [b](javascript:x)](https://example.com)",
        "[x]()",
        "a\x00b",
        "a\u202eb",
        "x" * 1001,
    ],
)
def test_all_other_markdown_is_refused(text: str) -> None:
    assert not accepts(Annotated[str, fields.rich_text(0, 1000)], text)


def test_plain_text_refuses_html_and_is_trimmed() -> None:
    line = Annotated[str, fields.plain_text(2, 20)]
    block = Annotated[str, fields.plain_block(0, 20)]
    assert TypeAdapter[str](line).validate_python("  5 < 6  ") == "5 < 6"
    assert TypeAdapter[str](block).validate_python("one\r\ntwo") == "one\ntwo"
    for bad in ("<b>x</b>", "a\nb", "a\x00b", "abc\u202edef", "   ", "x", "x" * 21):
        assert not accepts(line, bad), bad
    for bad in ("<i>", "a\x00b", "x" * 21):
        assert not accepts(block, bad), bad


@pytest.mark.parametrize(
    ("slug", "ok"),
    [
        ("everest-base-camp", True),
        ("abc", True),
        ("x" * 80, True),
        ("ab", False),
        ("x" * 81, False),
        ("Abc", False),
        ("a--b", False),
        ("-abc", False),
        ("abc-", False),
        ("abc\n", False),
        ("a_bc", False),
    ],
)
def test_slugs(slug: str, ok: bool) -> None:
    assert accepts(fields.Slug, slug) is ok


def test_a_range_reports_the_fault_on_max() -> None:
    kind = TypeAdapter(fields.DaysRange)
    assert kind.validate_python({"min": 3, "max": 3}).max == 3
    for bad in ({"min": 5, "max": 4}, {"min": 1, "max": 61}):
        with pytest.raises(ValidationError) as caught:
            kind.validate_python(bad)
        assert caught.value.errors()[0]["loc"] == ("max",)


def test_lists_refuse_repeats_and_numbers_are_strict() -> None:
    kind = Annotated[list[Annotated[str, fields.plain_text(2, 80)]], fields.unique(0, 2)]
    assert accepts(kind, ["one", "two"])
    for bad in (["one", "one"], ["one", " one "], ["one", "two", "three"]):
        assert not accepts(kind, bad)
    assert accepts(fields.PriceIn, {"amount": 100, "currency": "NPR"})
    for amount in (0, 100_000_001, 1.5, 100.0, "100", True):
        assert not accepts(fields.PriceIn, {"amount": amount, "currency": "NPR"}), amount
    assert not accepts(fields.PriceIn, {"amount": 100, "currency": "EUR"})
