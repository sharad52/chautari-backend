"""Deny by default (TB-07): every endpoint declares exactly one access level, and the
level matches the `security` the contract gives the operation."""

from functools import cache
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts

from app.core.access import Access, declare, route_access
from app.main import API_PREFIX, create_app
from tests.helpers import make_settings

CONTRACT = Path(__file__).resolve().parents[2] / "docs" / "api" / "openapi.yaml"
SCHEME_LEVELS = {"visitorBearer": Access.VISITOR, "adminBearer": Access.SUPERADMIN}


@cache
def contract_paths() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    paths: dict[str, Any] = document["paths"]
    return paths


def api_routes(app: FastAPI) -> list[RouteContext]:
    """Every endpoint under /api/v1. `app.routes` alone does not show those of included
    routers, so this walks into them."""
    return [
        route
        for route in iter_route_contexts(app.routes)
        if isinstance(route.original_route, APIRoute)
        and (route.path or "").startswith(API_PREFIX + "/")
    ]


def operations(route: RouteContext) -> list[tuple[str, dict[str, Any] | None]]:
    path_item = contract_paths().get((route.path or "").removeprefix(API_PREFIX), {})
    methods = sorted(route.methods or ())
    return [(method, path_item.get(method.lower())) for method in methods]


def expected_level(operation: dict[str, Any]) -> Access:
    security = operation.get("security")
    if security is None:  # the document default: X-BFF-Key only
        return Access.PUBLIC
    if security == []:
        return Access.WEBHOOK
    schemes = {name for requirement in security for name in requirement}
    levels = {SCHEME_LEVELS[name] for name in schemes if name in SCHEME_LEVELS}
    assert len(levels) == 1, f"ambiguous security {security}"
    return levels.pop()


def test_the_walk_finds_every_served_operation() -> None:
    """Without this, a walk that finds nothing would pass every test below."""
    app = create_app(make_settings())
    walked = {
        (method.lower(), route.path) for route in api_routes(app) for method in route.methods or ()
    }
    served = {
        (method, path)
        for path, item in app.openapi()["paths"].items()
        if path.startswith(API_PREFIX + "/")
        for method in item
    }
    assert len(walked) >= 13
    assert walked == served


def test_every_api_route_declares_exactly_one_access_level() -> None:
    for route in api_routes(create_app(make_settings())):
        assert len(route_access(route)) == 1, f"{route.path}: {route_access(route)}"


def test_every_api_route_exists_in_the_contract() -> None:
    for route in api_routes(create_app(make_settings())):
        for method, operation in operations(route):
            assert operation is not None, f"{method} {route.path} is not in openapi.yaml"


def test_declared_level_matches_contract_security() -> None:
    for route in api_routes(create_app(make_settings())):
        for method, operation in operations(route):
            assert operation is not None
            assert route_access(route) == {expected_level(operation)}, f"{method} {route.path}"


def test_undeclared_route_is_detected() -> None:
    app = FastAPI()
    app.add_api_route("/api/v1/x", lambda: None)
    (route,) = api_routes(app)
    assert route_access(route) == set()


def test_declared_route_is_found_through_nested_dependencies() -> None:
    app = FastAPI()
    app.add_api_route("/api/v1/x", lambda: None, dependencies=[declare(Access.PUBLIC)])
    (route,) = api_routes(app)
    assert route_access(route) == {Access.PUBLIC}


def test_expected_level_mapping() -> None:
    assert expected_level({}) == Access.PUBLIC
    assert expected_level({"security": []}) == Access.WEBHOOK
    assert expected_level({"security": [{"bffKey": [], "visitorBearer": []}]}) == Access.VISITOR
    assert expected_level({"security": [{"bffKey": [], "adminBearer": []}]}) == Access.SUPERADMIN
