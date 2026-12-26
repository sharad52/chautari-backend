"""Request and response bodies for /admin/auth, matching docs/api/openapi.yaml."""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BeforeValidator, Field, model_validator

from app.core.schemas import (
    GivenPassword,
    NewPassword,
    RequestModel,
    ResponseModel,
    Token,
    TokenPairOut,
)


def _tidy(value: object) -> object:
    return value.strip().upper() if isinstance(value, str) else value


Code = Annotated[str, Field(pattern=r"^[0-9]{6}$")]
# People type these from paper: case and outer spaces do not matter (F§5).
RecoveryCode = Annotated[str, BeforeValidator(_tidy), Field(pattern=r"^[A-Z2-9]{5}-[A-Z2-9]{5}$")]


class MfaTokenIn(RequestModel):
    mfa_token: Token


class MfaVerifyIn(RequestModel):
    mfa_token: Token
    code: Code | None = None
    recovery_code: RecoveryCode | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.code is None) == (self.recovery_code is None):
            msg = "Send either code or recoveryCode."
            raise ValueError(msg)
        return self


class MfaEnrolConfirmIn(RequestModel):
    mfa_token: Token
    code: Code


class MfaRotateConfirmIn(RequestModel):
    code: Code


class ReauthIn(RequestModel):
    password: GivenPassword | None = None
    code: Code | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.password is None) == (self.code is None):
            msg = "Send either password or code."
            raise ValueError(msg)
        return self


class ChangePasswordIn(RequestModel):
    current_password: GivenPassword
    new_password: NewPassword


class MfaChallengeOut(ResponseModel):
    mfa_token: str
    expires_at: datetime
    enrolment_required: bool


class MfaEnrolmentOut(ResponseModel):
    otpauth_uri: str
    secret: str


class AdminUserOut(ResponseModel):
    id: UUID
    email: str
    name: str
    role: Literal["superadmin"] = "superadmin"
    status: Literal["active", "disabled"]
    mfa_enrolled: bool
    last_login_at: datetime | None


class AdminSessionOut(TokenPairOut):
    admin: AdminUserOut


class MfaEnrolResultOut(AdminSessionOut):
    recovery_codes: list[str]


class RecoveryCodesOut(ResponseModel):
    recovery_codes: list[str]


class SessionInfoOut(ResponseModel):
    """Never the full address: only the start of it is stored."""

    id: UUID
    created_at: datetime
    last_seen_at: datetime
    user_agent: str | None
    ip_prefix: str
    current: bool


class AdminMeOut(AdminUserOut):
    idle_expires_at: datetime
    absolute_expires_at: datetime
    reauth_until: datetime | None
    recovery_codes_left: int


class ReauthOut(ResponseModel):
    reauth_until: datetime
