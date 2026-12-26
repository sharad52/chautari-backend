"""/admin/auth endpoints. Routers only translate HTTP to service calls."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.core.access import Access, declare
from app.core.bff import RequestMetaDep
from app.core.db import SessionDep
from app.core.ratelimit import admin_limiter
from app.core.schemas import LoginIn
from app.modules.admins.schemas import MfaChallengeOut
from app.modules.admins.service import AdminAuthService

router = APIRouter(prefix="/admin/auth", tags=["admin auth"])

PUBLIC = [declare(Access.PUBLIC)]


def auth_service(request: Request, session: SessionDep) -> AdminAuthService:
    state = request.app.state
    return AdminAuthService(
        session, state.services, state.settings, admin_limiter(request), state.queue
    )


AuthServiceDep = Annotated[AdminAuthService, Depends(auth_service)]


@router.post("/login", dependencies=PUBLIC)
async def login(body: LoginIn, meta: RequestMetaDep, service: AuthServiceDep) -> MfaChallengeOut:
    token, challenge, admin = await service.login(body.email, body.password, meta)
    return MfaChallengeOut(
        mfa_token=token,
        expires_at=challenge.expires_at,
        enrolment_required=admin.mfa_enrolled_at is None,
    )
