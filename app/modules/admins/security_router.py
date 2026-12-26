"""/admin/auth endpoints of the page "My security"."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, status

from app.core.bff import RequestMetaDep
from app.core.db import SessionDep
from app.core.ratelimit import admin_limiter
from app.modules.admins.schemas import ChangePasswordIn
from app.modules.admins.security import AdminSecurityService
from app.modules.admins.sessions import CurrentAdminDep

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
