"""/admin/auth endpoints. Routers only translate HTTP to service calls."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, status

from app.core.access import Access, declare
from app.core.bff import RequestMetaDep
from app.core.db import SessionDep
from app.core.ratelimit import admin_limiter
from app.core.schemas import LoginIn, RefreshIn, TokenPairOut
from app.core.security import IssuedTokens
from app.modules.admins.models import AdminUser
from app.modules.admins.schemas import (
    AdminMeOut,
    AdminSessionOut,
    AdminUserOut,
    MfaChallengeOut,
    MfaEnrolConfirmIn,
    MfaEnrolmentOut,
    MfaEnrolResultOut,
    MfaTokenIn,
    MfaVerifyIn,
    ReauthIn,
    ReauthOut,
)
from app.modules.admins.service import AdminAuthService
from app.modules.admins.sessions import CurrentAdminDep

router = APIRouter(prefix="/admin/auth", tags=["admin auth"])

PUBLIC = [declare(Access.PUBLIC)]


def auth_service(request: Request, session: SessionDep) -> AdminAuthService:
    state = request.app.state
    return AdminAuthService(
        session, state.services, state.settings, admin_limiter(request), state.queue
    )


AuthServiceDep = Annotated[AdminAuthService, Depends(auth_service)]


def pair_fields(tokens: IssuedTokens) -> dict[str, Any]:
    return {
        "access_token": tokens.access_token,
        "access_token_expires_at": tokens.access_expires_at,
        "refresh_token": tokens.refresh_token,
        "refresh_token_expires_at": tokens.refresh_expires_at,
    }


def session_fields(admin: AdminUser, tokens: IssuedTokens) -> dict[str, Any]:
    return pair_fields(tokens) | {"admin": AdminUserOut.model_validate(admin)}


@router.post("/login", dependencies=PUBLIC)
async def login(body: LoginIn, meta: RequestMetaDep, service: AuthServiceDep) -> MfaChallengeOut:
    token, challenge, admin = await service.login(body.email, body.password, meta)
    return MfaChallengeOut(
        mfa_token=token,
        expires_at=challenge.expires_at,
        enrolment_required=not admin.mfa_enrolled,
    )


@router.post("/mfa/verify", dependencies=PUBLIC)
async def mfa_verify(
    body: MfaVerifyIn, meta: RequestMetaDep, service: AuthServiceDep
) -> AdminSessionOut:
    admin, tokens = await service.verify(body.mfa_token, body.code, body.recovery_code, meta)
    return AdminSessionOut.model_validate(session_fields(admin, tokens))


@router.post("/mfa/enrol", dependencies=PUBLIC)
async def mfa_enrol(
    body: MfaTokenIn, meta: RequestMetaDep, service: AuthServiceDep
) -> MfaEnrolmentOut:
    secret, uri = await service.start_enrolment(body.mfa_token, meta)
    return MfaEnrolmentOut(otpauth_uri=uri, secret=secret)


@router.post("/mfa/enrol/confirm", dependencies=PUBLIC)
async def mfa_enrol_confirm(
    body: MfaEnrolConfirmIn, meta: RequestMetaDep, service: AuthServiceDep
) -> MfaEnrolResultOut:
    admin, tokens, codes = await service.confirm_enrolment(body.mfa_token, body.code, meta)
    return MfaEnrolResultOut.model_validate(
        session_fields(admin, tokens) | {"recovery_codes": codes}
    )


@router.post("/refresh", dependencies=PUBLIC)
async def refresh(body: RefreshIn, meta: RequestMetaDep, service: AuthServiceDep) -> TokenPairOut:
    return TokenPairOut.model_validate(pair_fields(await service.refresh(body.refresh_token, meta)))


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, dependencies=PUBLIC)
async def logout(body: RefreshIn, meta: RequestMetaDep, service: AuthServiceDep) -> None:
    await service.logout(body.refresh_token, meta)


@router.get("/me")
async def me(current: CurrentAdminDep, service: AuthServiceDep) -> AdminMeOut:
    limits = await service.session_limits(current)
    return AdminMeOut.model_validate(
        AdminUserOut.model_validate(current.admin).model_dump() | limits
    )


@router.post("/reauth")
async def reauth(
    body: ReauthIn, current: CurrentAdminDep, meta: RequestMetaDep, service: AuthServiceDep
) -> ReauthOut:
    until = await service.reauth(current, body.password, body.code, meta)
    return ReauthOut(reauth_until=until)
