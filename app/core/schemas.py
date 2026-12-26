"""Field types and base models the request and response bodies share.

Request models forbid unknown fields, so a client cannot slip in `role`,
`status` or an owner id. Field names are camelCase on the wire.
"""

import unicodedata
from datetime import datetime
from typing import Annotated

from email_validator import EmailNotValidError, validate_email
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
)
from pydantic.alias_generators import to_camel

EMAIL_MAX = 254


def _normalise_email(value: object) -> object:
    return value.strip().lower() if isinstance(value, str) else value


def _check_email(value: str) -> str:
    try:
        validate_email(value, check_deliverability=False)
    except EmailNotValidError as exc:
        msg = "Enter a valid email address."
        raise ValueError(msg) from exc
    return value


def plain_line(minimum: int) -> AfterValidator:
    """One line of text with at least `minimum` visible characters. Joiners stay allowed:
    Devanagari names use them."""

    def check(value: str) -> str:
        categories = [unicodedata.category(char) for char in value]
        if any(category in {"Cc", "Cs", "Zl", "Zp"} for category in categories):
            msg = "Line breaks and control characters are not allowed."
            raise ValueError(msg)
        if sum(category[0] not in "CZ" for category in categories) < minimum:
            msg = "Enter some visible text."
            raise ValueError(msg)
        return value

    return AfterValidator(check)


# Emails are stored lowercase and stripped (VA-02). Passwords are never altered.
Email = Annotated[
    str,
    BeforeValidator(_normalise_email),
    Field(max_length=EMAIL_MAX),
    AfterValidator(_check_email),
]
NewPassword = Annotated[str, Field(min_length=12, max_length=128)]
GivenPassword = Annotated[str, Field(min_length=1, max_length=128)]
Token = Annotated[str, Field(min_length=32, max_length=512)]
FullName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=2, max_length=80),
    plain_line(2),
]
Captcha = Annotated[str | None, Field(default=None, max_length=2048)]


class RequestModel(BaseModel):
    # Only camelCase keys are accepted: `full_name` is an unknown field, not an alias.
    # FastAPI builds these from JSON; code never calls their constructors by name,
    # so the plugin's warning about by-name construction does not apply.
    model_config = ConfigDict(  # type: ignore[pydantic-alias]
        extra="forbid", alias_generator=to_camel, validate_by_name=False
    )


class ResponseModel(BaseModel):
    # Built in code from ORM objects (by attribute name), written out in camelCase.
    model_config = ConfigDict(alias_generator=to_camel, from_attributes=True, validate_by_name=True)


class LoginIn(RequestModel):
    email: Email
    password: GivenPassword
    captcha_token: Captcha


class RefreshIn(RequestModel):
    refresh_token: Token


class TokenPairOut(ResponseModel):
    access_token: str
    access_token_expires_at: datetime
    refresh_token: str
    refresh_token_expires_at: datetime
