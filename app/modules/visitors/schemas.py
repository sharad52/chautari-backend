"""Request and response bodies for /auth, matching docs/api/openapi.yaml.

Request models forbid unknown fields, so a client cannot slip in `role`,
`status` or an owner id. Field names are camelCase on the wire.
"""

import unicodedata
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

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


def _plain_line(minimum: int) -> AfterValidator:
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
    _plain_line(2),
]
TermsVersion = Annotated[str, Field(max_length=20), _plain_line(1)]
Phone = Annotated[str, Field(pattern=r"^\+[1-9]\d{6,14}$")]
Country = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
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


class SignupIn(RequestModel):
    full_name: FullName
    email: Email
    phone: Phone
    country: Country
    password: NewPassword
    accept_terms: Literal[True]
    terms_version: TermsVersion
    captcha_token: Captcha  # accepted and ignored for now (D4)


class TokenIn(RequestModel):
    token: Token


class EmailIn(RequestModel):
    email: Email
    captcha_token: Captcha


class LoginIn(RequestModel):
    email: Email
    password: GivenPassword
    captcha_token: Captcha


class RefreshIn(RequestModel):
    refresh_token: Token


class ResetPasswordIn(RequestModel):
    token: Token
    password: NewPassword


class ChangePasswordIn(RequestModel):
    current_password: GivenPassword
    new_password: NewPassword


class PasswordConfirmIn(RequestModel):
    password: GivenPassword


class ProfileUpdateIn(RequestModel):
    full_name: FullName
    phone: Phone
    country: Country


class VisitorOut(ResponseModel):
    id: UUID
    email: str
    full_name: str
    phone: str
    country: str
    email_verified_at: datetime | None
    status: Literal["active", "disabled"]
    created_at: datetime
    last_login_at: datetime | None


class TokenPairOut(ResponseModel):
    access_token: str
    access_token_expires_at: datetime
    refresh_token: str
    refresh_token_expires_at: datetime


class VisitorSessionOut(TokenPairOut):
    visitor: VisitorOut
