"""/admin/dashboard for superadmins."""

from fastapi import APIRouter, Depends, Request

from app.core.db import SessionDep
from app.modules.admins.sessions import current_admin
from app.modules.dashboard.schemas import DashboardOut
from app.modules.dashboard.service import DashboardService

router = APIRouter(prefix="/admin", tags=["admin system"], dependencies=[Depends(current_admin)])


@router.get("/dashboard")
async def dashboard(request: Request, session: SessionDep) -> DashboardOut:
    return await DashboardService(session, request.app.state.services).show()
