"""The checker the integration tests use on every answer (tests/contract.py)."""

from typing import Any

import httpx
import pytest

from tests.contract import ContractError, check, seen

SESSION = {
    "id": "0192f0c1-0000-7000-8000-000000000001",
    "createdAt": "2027-03-01T06:00:00Z",
    "lastSeenAt": "2027-03-01T06:00:00Z",
    "ipPrefix": "203.0.113.0/24",
    "current": True,
}
PROBLEM = {
    "type": "https://errors.example.com/not_found",
    "title": "Not found.",
    "status": 404,
    "code": "not_found",
    "requestId": "request-1",
}
SESSIONS = "/admin/auth/sessions"


def answer(
    body: Any, status: int = 200, method: str = "GET", path: str = SESSIONS, kind: str = "json"
) -> httpx.Response:
    request = httpx.Request(method, f"http://testserver/api/v1{path}")
    if body is None:
        return httpx.Response(status, request=request)
    headers = {"Content-Type": f"application/{kind}"}
    return httpx.Response(status, json=body, headers=headers, request=request)


def complaint(response: httpx.Response) -> str:
    with pytest.raises(ContractError) as caught:
        check(response)
    return str(caught.value)


def test_a_right_answer_passes_and_is_remembered() -> None:
    seen.discard(("get", SESSIONS))
    check(answer([SESSION, SESSION | {"userAgent": "Firefox"}]))
    assert ("get", SESSIONS) in seen
    check(answer(None, 204, "DELETE", f"{SESSIONS}/{SESSION['id']}"))
    assert ("delete", f"{SESSIONS}/{{id}}") in seen


def test_a_wrong_type_is_named() -> None:
    said = complaint(answer([SESSION | {"current": "yes"}]))
    assert "GET /admin/auth/sessions 200" in said
    assert "$[0].current" in said


def test_a_missing_field_is_named() -> None:
    body = {name: value for name, value in SESSION.items() if name != "current"}
    assert "current" in complaint(answer([body]))


def test_a_null_where_none_is_allowed_is_named() -> None:
    assert "$[0].userAgent" in complaint(answer([SESSION | {"userAgent": None}]))


def test_a_field_the_contract_does_not_know_is_named() -> None:
    assert "tokenHash" in complaint(answer([SESSION | {"tokenHash": "x"}]))


def test_a_status_the_contract_does_not_list_is_named() -> None:
    assert "GET /admin/auth/sessions 201" in complaint(answer([SESSION], 201))
    gone = answer(PROBLEM, 404, kind="problem+json")
    assert "GET /admin/auth/sessions 404" in complaint(gone)


def test_an_error_every_operation_may_give_needs_no_listing() -> None:
    limited = PROBLEM | {"status": 429, "code": "rate_limited"}
    check(answer(limited, 429, kind="problem+json"))


def test_an_error_must_be_a_problem_document() -> None:
    assert "code" in complaint(answer({"detail": "Not found"}, 401, kind="problem+json"))
    unauthorized = PROBLEM | {"status": 401, "code": "unauthorized"}
    assert "problem+json" in complaint(answer(unauthorized, 401))


def test_a_body_where_the_contract_has_none_is_named() -> None:
    path = f"{SESSIONS}/{SESSION['id']}"
    assert "body" in complaint(answer({"ok": True}, 204, "DELETE", path))


def test_the_message_holds_no_values() -> None:
    secret = "a-very-secret-value"
    assert secret not in complaint(answer([SESSION | {"current": secret}]))
    assert secret not in complaint(answer([secret]))


def test_what_is_not_in_the_contract_is_ignored() -> None:
    check(answer({"anything": 1}, path="/health/live"))
    check(answer({"detail": "x"}, 404, path="/no/such/page"))
