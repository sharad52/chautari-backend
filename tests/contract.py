"""Checks real answers against docs/api/openapi.yaml, the contract with the frontend.

`tests.helpers.running_client` runs `check` on every answer, so each integration test also
tests the contract. The message names the operation and the place, never a value.
"""

import copy
import os
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import yaml
from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import ValidationError

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "docs" / "api" / "openapi.yaml"
PREFIX = "/api/v1"
METHODS = {"get", "post", "put", "patch", "delete"}
# What any operation may answer: the contract does not repeat these everywhere.
ALWAYS = {401, 403, 405, 413, 422, 429, 503}
# Proposed to the frontend, not yet in the contract (docs/superpowers/plans/
# 2026-12-27-contract-and-e2e.md). Remove each line once the contract has it.
PROPOSED_STATUSES = {
    ("delete", "/admin/auth/sessions/{id}"): 409,  # the summary says so, the list does not
    ("delete", "/admin/faqs/{id}"): 409,  # in_use: the homepage shows it
    ("delete", "/admin/testimonials/{id}"): 409,
    ("get", "/admin/site-settings"): 404,  # nothing saved yet
    ("put", "/admin/site-settings"): 404,
    ("get", "/public/site-settings"): 404,
}
FIRST_ERROR = 400
Json = dict[str, Any]
Operation = tuple[str, str]

# The operations that gave a checked success.
seen: set[Operation] = set()

formats = FormatChecker(formats=())


@formats.checks("uuid", raises=ValueError)
def _is_uuid(value: object) -> bool:
    return not isinstance(value, str) or bool(UUID(value))


@formats.checks("date-time", raises=ValueError)
def _is_date_time(value: object) -> bool:
    return not isinstance(value, str) or datetime.fromisoformat(value).tzinfo is not None


class ContractError(AssertionError):
    """An answer the frontend does not expect."""


@cache
def contract() -> Json:
    document: Json = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return document


def _close(schema: Any) -> None:
    """Refuse fields the contract does not name, at every place a value can stand. Not
    inside `allOf` and `oneOf`: those parts only see their own fields."""
    if not isinstance(schema, dict):
        return
    if {"$ref", "allOf", "oneOf", "properties"} & set(schema):
        schema.setdefault("unevaluatedProperties", False)
    _close_inside(schema)


def _close_inside(schema: Json) -> None:
    for part in (*schema.get("allOf", []), *schema.get("oneOf", [])):
        _close_inside(part)
    for value in schema.get("properties", {}).values():
        _close(value)
    _close(schema.get("items"))
    _close(schema.get("additionalProperties"))


@cache
def _components() -> Json:
    components: Json = copy.deepcopy(contract()["components"])
    schemas = components["schemas"]
    # Also proposed. As written no guide page can match: the closed part refuses the fields
    # that PublicGuideDetail adds. And most homepage sections match several parts at once.
    del schemas["PublicGuide"]["additionalProperties"]
    for part in schemas["HomepageSection"]["properties"]["data"]["oneOf"]:
        part["additionalProperties"] = False
    # And the public settings leave these three open. The admin's schema names their fields.
    settings = schemas["SiteSettingsUpdate"]["properties"]
    for name in ("contact", "social", "emergencyNumbers"):
        schemas["PublicSiteSettings"]["properties"][name] = copy.deepcopy(settings[name])
    for schema in schemas.values():
        _close_inside(schema)
    return components


@cache
def _validator(ref: str | None, operation: Operation, status: str) -> Draft202012Validator:
    if ref is None:
        method, path = operation
        response = _resolved(contract()["paths"][path][method]["responses"][status])
        schema = copy.deepcopy(response["content"]["application/json"]["schema"])
    else:
        schema = {"$ref": ref}
    _close(schema)
    return Draft202012Validator(schema | {"components": _components()}, format_checker=formats)


def _resolved(response: Json) -> Json:
    if "$ref" in response:
        found: Json = contract()["components"]["responses"][response["$ref"].rsplit("/", 1)[1]]
        return found
    return response


@cache
def _templates() -> list[tuple[re.Pattern[str], str]]:
    """Fixed paths first: `/admin/media/upload` is not `/admin/media/{id}`."""
    paths = sorted(contract()["paths"], key=lambda path: path.count("{"))
    return [(re.compile(re.sub(r"\{\w+\}", "[^/]+", path)), path) for path in paths]


def operation_of(request: httpx.Request) -> Operation | None:
    path = request.url.path
    if not path.startswith(PREFIX + "/"):
        return None
    for pattern, template in _templates():
        if pattern.fullmatch(path.removeprefix(PREFIX)):
            method = request.method.lower()
            return (method, template) if method in contract()["paths"][template] else None
    return None


def _deepest(error: ValidationError) -> ValidationError:
    """In a `oneOf`, the complaint of the part that fits best."""
    while error.context:
        error = max(error.context, key=lambda part: len(part.absolute_path))
    return error


def _described(error: ValidationError) -> str:
    error = _deepest(error)
    rule = error.validator
    instance: Any = error.instance
    if rule == "required":
        required: Any = error.validator_value
        missing = [name for name in required if name not in instance]
        return f"{error.json_path}: missing {', '.join(missing)}"
    if rule == "unevaluatedProperties":
        names = re.findall(r"'(\w+)'", error.message)  # it lists names, not values
        return f"{error.json_path}: not in the contract: {', '.join(names)}"
    return f"{error.json_path}: breaks {rule}"


def _complaints(response: httpx.Response, operation: Operation) -> Iterator[str]:
    method, path = operation
    status = str(response.status_code)
    listed = contract()["paths"][path][method]["responses"]
    is_error = response.status_code >= FIRST_ERROR
    proposed = PROPOSED_STATUSES.get(operation) == response.status_code
    if status not in listed and response.status_code not in ALWAYS and not proposed:
        yield "a status the contract does not list"
        return
    if not is_error and not _resolved(listed[status]).get("content"):
        if response.content:
            yield "a body, where the contract has none"
        return
    kind = response.headers.get("Content-Type", "").split(";")[0]
    expected = "application/problem+json" if is_error else "application/json"
    if kind != expected:
        yield f"the type is {kind or 'missing'}, not {expected}"
        return
    problem = "#/components/schemas/Problem" if is_error else None
    validator = _validator(problem, operation, status)
    yield from map(_described, validator.iter_errors(response.json()))


def check(response: httpx.Response) -> None:
    """Raise `ContractError` if the frontend could not use this answer."""
    operation = operation_of(response.request)
    if operation is None:
        return
    complaints = list(_complaints(response, operation))
    if complaints:
        name = f"{operation[0].upper()} {operation[1]} {response.status_code}"
        raise ContractError(f"{name}: {'; '.join(complaints[:5])}")
    if response.is_success:
        seen.add(operation)


def _check_or_note(response: httpx.Response) -> None:
    """With CONTRACT_FOUND=<file>, note every difference there instead of failing."""
    found = os.environ.get("CONTRACT_FOUND")
    try:
        check(response)
    except ContractError as exc:
        if not found:
            raise
        with Path(found).open("a", encoding="utf-8") as notes:
            notes.write(f"{exc}\n")


@contextmanager
def expecting_a_failure(client: httpx.AsyncClient) -> Iterator[None]:
    """For a test that makes the API fail on purpose: a 500 is in no contract."""
    hooks = client.event_hooks
    client.event_hooks = {"response": []}
    try:
        yield
    finally:
        client.event_hooks = hooks


def operations() -> set[Operation]:
    return {
        (method, path)
        for path, item in contract()["paths"].items()
        for method in item
        if method in METHODS
    }


async def check_answer(response: httpx.Response) -> None:
    """The response hook of an `httpx.AsyncClient`."""
    await response.aread()
    _check_or_note(response)


def _notes(half: str) -> Path:
    return ROOT / f".contract-seen.{half}"


def write_seen(half: str) -> None:
    lines = sorted(f"{method} {path}" for method, path in seen)
    _notes(half).write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    """After both halves of the integration tests: was every operation checked?"""
    checked = {line for half in ("1", "2") for line in _notes(half).read_text("utf-8").splitlines()}
    missing = sorted({f"{method} {path}" for method, path in operations()} - checked)
    total = len(operations())
    print(f"Contract: {total - len(missing)} of {total} operations gave a checked success")  # noqa: T201
    for name in missing:
        print(f"  never: {name}")  # noqa: T201
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
