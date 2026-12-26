"""Access levels (TB-07): every endpoint says who may call it.

A route declares its level through a dependency: `declare(Access.PUBLIC)` for
open endpoints, or an auth dependency registered with `register_access` (the
visitor session dependency is `VISITOR`). `route_access` finds the levels in a
route's dependency tree; a test fails for any API route without exactly one.
"""

from collections.abc import Callable
from enum import StrEnum
from typing import Any

from fastapi import Depends, Request
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, RouteContext

from app.core.errors import UnauthorizedError


class Access(StrEnum):
    PUBLIC = "public"
    VISITOR = "visitor"
    SUPERADMIN = "superadmin"
    WEBHOOK = "webhook"


_LEVELS: dict[Callable[..., Any], Access] = {}


def register_access(dependency: Callable[..., Any], level: Access) -> None:
    """Mark `dependency` as granting `level` wherever a route depends on it."""
    _LEVELS[dependency] = level


def _marker(level: Access) -> Callable[[], None]:
    def marker() -> None:
        return None

    marker.__name__ = f"access_{level.value}"
    register_access(marker, level)
    return marker


_MARKERS = {level: _marker(level) for level in (Access.PUBLIC, Access.WEBHOOK)}


def declare(level: Access) -> Any:
    """A route dependency declaring an open level (public or webhook)."""
    if level not in _MARKERS:
        msg = f"{level} access comes from its auth dependency, not declare()"
        raise ValueError(msg)
    return Depends(_MARKERS[level])


def _levels(dependant: Dependant) -> set[Access]:
    found: set[Access] = set()
    if dependant.call is not None and dependant.call in _LEVELS:
        found.add(_LEVELS[dependant.call])
    for child in dependant.dependencies:
        found |= _levels(child)
    return found


def route_access(route: APIRoute | RouteContext) -> set[Access]:
    return _levels(route.dependant)


def bearer_token(request: Request) -> str:
    """The token from `Authorization: Bearer ...`. 401 without one."""
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        raise UnauthorizedError
    return value.strip()
