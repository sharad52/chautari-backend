"""/admin/audit-logs: read only. Entries cannot be created, changed, deleted or exported
through the API (AU-05)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.core.db import SessionDep
from app.modules.admins.sessions import current_admin
from app.modules.audit.schemas import AuditFilters, AuditLogOut, AuditLogPageOut
from app.modules.audit.service import AuditService

router = APIRouter(
    prefix="/admin/audit-logs", tags=["admin system"], dependencies=[Depends(current_admin)]
)


def audit_service(request: Request, session: SessionDep) -> AuditService:
    return AuditService(session, request.app.state.services.clock)


AuditServiceDep = Annotated[AuditService, Depends(audit_service)]


# exclude_unset: a hidden change is sent as `path` and `redacted`, without values.
@router.get("", response_model_exclude_unset=True)
async def list_audit_logs(
    filters: Annotated[AuditFilters, Query()], service: AuditServiceDep
) -> AuditLogPageOut:
    entries, total = await service.list(filters)
    items = [AuditLogOut.of(entry) for entry in entries]
    return AuditLogPageOut.model_validate(filters.meta(total) | {"items": items})


@router.get("/{id}", response_model_exclude_unset=True)
async def get_audit_log(id: UUID, service: AuditServiceDep) -> AuditLogOut:  # noqa: A002
    return AuditLogOut.of(await service.get(id))
