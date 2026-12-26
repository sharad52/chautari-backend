"""Every operation of docs/api/openapi.yaml in the built areas, compared with what the
app serves.

The app's side comes from the running code (`create_app().openapi()`), not from the
exported file, so it cannot be out of date.
"""

from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.main import create_app
from tests.helpers import make_settings

CONTRACT = Path(__file__).resolve().parents[2] / "docs" / "api" / "openapi.yaml"
METHODS = {"get", "post", "put", "patch", "delete"}
Json = dict[str, Any]


@cache
def contract() -> Json:
    document: Json = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return document


@cache
def served() -> Json:
    return create_app(make_settings()).openapi()


BUILT_PATHS = (
    "/auth/",
    "/admin/auth/",
    "/admin/audit-logs",
    "/admin/media",
    "/admin/site-settings",
    "/admin/homepage",
    "/admin/destinations",
    "/admin/routes",
    "/admin/guides",
    "/admin/packages",
    "/admin/departures",
    "/admin/pages",
    "/admin/faqs",
    "/admin/testimonials",
    "/public/",
    "/bookings",
    "/payments",
)
# In the contract, not built yet: this list must only get shorter.
NOT_BUILT = {
    ("post", "/admin/auth/password"),
    ("post", "/admin/auth/mfa/recovery-codes"),
    ("get", "/admin/auth/sessions"),
    ("post", "/admin/auth/sessions/revoke-others"),
    ("post", "/admin/auth/mfa/rotate"),
    ("post", "/admin/auth/mfa/rotate/confirm"),
    ("delete", "/admin/auth/sessions/{id}"),
    ("get", "/bookings"),
    ("post", "/bookings"),
    ("get", "/bookings/{bookingNumber}"),
    ("post", "/bookings/{bookingNumber}/cancel"),
    ("post", "/bookings/{bookingNumber}/cancellation-request"),
    ("post", "/payments"),
    ("post", "/payments/{id}/return"),
    ("post", "/payments/webhooks/{provider}"),
}


def operations_of(document: Json, prefix: str = "") -> dict[tuple[str, str], Json]:
    return {
        (method, path.removeprefix(prefix)): operation
        for path, item in document["paths"].items()
        if path.removeprefix(prefix).startswith(BUILT_PATHS)
        for method, operation in item.items()
        if method in METHODS
    }


def resolve(document: Json, schema: Json) -> tuple[set[str], set[str]]:
    """The property names and the required ones, following $ref and allOf.

    Of a list: those of its items."""
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[1]
        return resolve(document, document["components"]["schemas"][name])
    if schema.get("type") == "array":
        return resolve(document, schema["items"])
    properties, required = set(schema.get("properties", {})), set(schema.get("required", []))
    for part in schema.get("allOf", []):
        more_properties, more_required = resolve(document, part)
        properties |= more_properties
        required |= more_required
    return properties, required


def json_schema(part: Json) -> Json | None:
    """The body's schema, of JSON or of an upload form."""
    content = part.get("content", {})
    body = content.get("application/json") or content.get("multipart/form-data") or {}
    schema: Json | None = body.get("schema")
    return schema


def success(operation: Json) -> dict[str, Json]:
    return {code: body for code, body in operation["responses"].items() if code.startswith("2")}


IN_CONTRACT = operations_of(contract())
OPERATIONS = {key: value for key, value in IN_CONTRACT.items() if key not in NOT_BUILT}


def test_every_built_operation_is_compared_and_nothing_else_is_served() -> None:
    assert set(IN_CONTRACT) >= NOT_BUILT
    assert len(OPERATIONS) == 96
    assert set(operations_of(served(), "/api/v1")) == set(OPERATIONS)


@pytest.mark.parametrize("key", OPERATIONS, ids=" ".join)
def test_operation_matches_the_contract(key: tuple[str, str]) -> None:
    ours, theirs = operations_of(served(), "/api/v1")[key], OPERATIONS[key]

    assert set(success(ours)) == set(success(theirs))

    assert ("requestBody" in ours) == ("requestBody" in theirs)
    if "requestBody" in theirs:
        our_body = json_schema(ours["requestBody"])
        shared = theirs["requestBody"].get("$ref", "").rsplit("/", 1)[-1]
        their_body = json_schema(
            contract()["components"]["requestBodies"][shared] if shared else theirs["requestBody"]
        )
        assert our_body
        assert their_body
        assert resolve(served(), our_body) == resolve(contract(), their_body)

    for code, response in success(theirs).items():
        their_schema, our_schema = json_schema(response), json_schema(success(ours)[code])
        if their_schema is None:
            assert not our_schema
            continue
        assert our_schema
        our_properties, _ = resolve(served(), our_schema)
        their_properties, their_required = resolve(contract(), their_schema)
        assert their_required
        assert their_required <= our_properties <= their_properties


@pytest.mark.parametrize("key", OPERATIONS, ids=" ".join)
def test_query_parameters_match_the_contract(key: tuple[str, str]) -> None:
    ours, theirs = operations_of(served(), "/api/v1")[key], OPERATIONS[key]

    def query_names(document: Json, operation: Json) -> set[str]:
        names = set()
        for given in operation.get("parameters", []):
            found = given
            if "$ref" in given:
                found = document["components"]["parameters"][given["$ref"].rsplit("/", 1)[1]]
            if found["in"] == "query":
                names.add(found["name"])
        return names

    # The frontend's guide list filters by availability; the contract does not have it yet.
    extra = {"availability"} if key == ("get", "/admin/guides") else set()
    assert query_names(served(), ours) == query_names(contract(), theirs) | extra
