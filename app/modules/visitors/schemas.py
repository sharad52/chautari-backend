"""Request and response bodies for /auth, matching docs/api/openapi.yaml."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import Field

from app.core.pagination import PageMetaOut, PageParams, SearchText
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
from app.modules.visitors.models import Visitor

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


class VisitorFilters(PageParams):
    q: SearchText | None = None
    sort: Literal["-createdAt", "fullName"] = "-createdAt"
    status: Literal["active", "disabled"] | None = None


class AdminVisitorOut(ResponseModel):
    """For the list: no phone number (AC-07)."""

    id: UUID
    full_name: str
    email: str
    country: str
    status: Literal["active", "disabled"]
    booking_count: int
    created_at: datetime
    last_login_at: datetime | None

    @classmethod
    def of(cls, visitor: Visitor, booking_count: int, **more: Any) -> Self:
        names = AdminVisitorOut.model_fields.keys() - {"booking_count"}
        columns = {name: getattr(visitor, name) for name in names}
        return cls.model_validate(columns | {"booking_count": booking_count} | more)


class AdminVisitorDetailOut(AdminVisitorOut):
    phone: str
    booking_numbers: list[str]


class AdminVisitorPageOut(PageMetaOut):
    items: list[AdminVisitorOut]
