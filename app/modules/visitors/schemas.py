"""Request and response bodies for /auth, matching docs/api/openapi.yaml."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from app.core.schemas import (
    Captcha,
    Email,
    FullName,
    GivenPassword,
    NewPassword,
    RequestModel,
    ResponseModel,
    Token,
    TokenPairOut,
    plain_line,
)

TermsVersion = Annotated[str, Field(max_length=20), plain_line(1)]
Phone = Annotated[str, Field(pattern=r"^\+[1-9]\d{6,14}$")]
Country = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]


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


class VisitorSessionOut(TokenPairOut):
    visitor: VisitorOut
