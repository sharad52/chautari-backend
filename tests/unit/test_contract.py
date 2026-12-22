"""Keep the backend's error format in step with docs/api/openapi.yaml.

If the contract changes, these fail until the code follows (or the change is
taken back), so a mismatch cannot ship silently.
"""

from functools import cache
from pathlib import Path
from typing import Any

import yaml

from app.core.errors import TITLES, ErrorCode, FieldError, Problem

CONTRACT = Path(__file__).resolve().parents[2] / "docs" / "api" / "openapi.yaml"


@cache
def schemas() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    result: dict[str, Any] = document["components"]["schemas"]
    return result


def wire_names(model: type[Problem] | type[FieldError]) -> set[str]:
    return {field.alias or name for name, field in model.model_fields.items()}


def test_error_codes_match_the_contract() -> None:
    contract_codes = set(schemas()["Problem"]["properties"]["code"]["enum"])
    assert {code.value for code in ErrorCode} == contract_codes


def test_every_code_has_a_title() -> None:
    assert set(TITLES) == set(ErrorCode)


def test_problem_fields_match_the_contract() -> None:
    contract = schemas()["Problem"]
    assert wire_names(Problem) == set(contract["properties"])
    assert set(contract["required"]) <= wire_names(Problem)


def test_field_error_matches_the_contract() -> None:
    contract = schemas()["FieldError"]
    assert wire_names(FieldError) == set(contract["properties"])
    assert set(contract["required"]) == wire_names(FieldError)


def test_problem_responses_use_problem_json() -> None:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    for name, response in document["components"]["responses"].items():
        content = response.get("content", {})
        if "Problem" in str(content):
            assert set(content) == {"application/problem+json"}, name
