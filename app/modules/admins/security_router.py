"""/admin/auth endpoints of the page "My security"."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request, status

from app.core.bff import RequestMetaDep
from app.core.db import SessionDep
from app.core.ratelimit import admin_limiter
from app.modules.admins.schemas import (
    ChangePasswordIn,
    MfaEnrolmentOut,
    MfaRotateConfirmIn,
    RecoveryCodesOut,
    SessionInfoOut,
)
from app.modules.admins.security import AdminSecurityService
from app.modules.admins.sessions import CurrentAdminDep, RecentReauthDep

router = APIRouter(prefix="/admin/auth", tags=["admin auth"])


def security_service(request: Request, session: SessionDep) -> AdminSecurityService:
    state = request.app.state
    return AdminSecurityService(
        session, state.services, state.settings, admin_limiter(request), state.queue
    )


SecurityServiceDep = Annotated[AdminSecurityService, Depends(security_service)]


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    body: ChangePasswordIn,
    current: CurrentAdminDep,
    meta: RequestMetaDep,
    service: SecurityServiceDep,
) -> None:
    await service.change_password(current, body.current_password, body.new_password, meta)


@router.post("/mfa/recovery-codes")
async def new_recovery_codes(
    current: RecentReauthDep, meta: RequestMetaDep, service: SecurityServiceDep
) -> RecoveryCodesOut:
    return RecoveryCodesOut(recovery_codes=await service.new_recovery_codes(current, meta))


@router.get("/sessions", response_model_exclude_none=True)
async def list_sessions(
    current: CurrentAdminDep, service: SecurityServiceDep
) -> list[SessionInfoOut]:
    return [
        SessionInfoOut(
            id=item.id,
            created_at=item.created_at,
            last_seen_at=item.last_seen_at,
            user_agent=item.user_agent,
            ip_prefix=item.ip_prefix,
            current=item.id == current.session.id,
        )
        for item in await service.list_sessions(current)
    ]


@router.post("/sessions/revoke-others", status_code=status.HTTP_204_NO_CONTENT)
async def end_other_sessions(
    current: CurrentAdminDep, meta: RequestMetaDep, service: SecurityServiceDep
) -> None:
    await service.end_other_sessions(current, meta)


@router.delete("/sessions/{id}", status_code=status.HTTP_204_NO_CONTENT)
async def end_session(
    session_id: Annotated[UUID, Path(alias="id")],
    current: CurrentAdminDep,
    meta: RequestMetaDep,
    service: SecurityServiceDep,
) -> None:
    await service.end_session(current, session_id, meta)


@router.post("/mfa/rotate")
async def start_new_authenticator(
    current: RecentReauthDep, meta: RequestMetaDep, service: SecurityServiceDep
) -> MfaEnrolmentOut:
    secret, uri = await service.start_new_authenticator(current, meta)
    return MfaEnrolmentOut(otpauth_uri=uri, secret=secret)


@router.post("/mfa/rotate/confirm", status_code=status.HTTP_204_NO_CONTENT)
async def confirm_new_authenticator(
    body: MfaRotateConfirmIn,
    current: CurrentAdminDep,
    meta: RequestMetaDep,
    service: SecurityServiceDep,
) -> None:
    await service.confirm_new_authenticator(current, body.code, meta)
