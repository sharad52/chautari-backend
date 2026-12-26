"""The superadmin behind a change, and where the request came from: what a service needs
to save the change and record it."""

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends

from app.core.bff import RequestMeta, RequestMetaDep
from app.core.errors import ErrorCode, ForbiddenError
from app.modules.admins.actions import actor_of
from app.modules.admins.models import AdminUser
from app.modules.admins.sessions import CurrentAdminDep, RecentReauthDep
from app.modules.audit.service import AuditService, Change


@dataclass(frozen=True)
class Editor:
    admin: AdminUser
    meta: RequestMeta
    # Until when the password check of this session counts.
    reauth_until: datetime | None

    @property
    def id(self) -> UUID:
        return self.admin.id

    def require_reauth(self, now: datetime) -> None:
        """For an action that only sometimes needs it (SA-09)."""
        if self.reauth_until is None or self.reauth_until <= now:
            raise ForbiddenError(code=ErrorCode.REAUTH_REQUIRED)

    async def record(
        self,
        audit: AuditService,
        action: str,
        entity: tuple[str, Any | None],
        changes: list[Change] | None = None,
    ) -> None:
        entity_type, entity_id = entity
        await audit.record(
            actor_of(self.admin),
            f"{entity_type}.{action}",
            "success",
            meta=self.meta,
            entity=(entity_type, None if entity_id is None else str(entity_id)),
            changes=changes or (),
        )


async def editor(current: CurrentAdminDep, meta: RequestMetaDep) -> Editor:
    return Editor(current.admin, meta, current.session.reauth_until)


async def reauthed_editor(current: RecentReauthDep, meta: RequestMetaDep) -> Editor:
    return Editor(current.admin, meta, current.session.reauth_until)


EditorDep = Annotated[Editor, Depends(editor)]
# For deleting and cancelling: the password was confirmed in the last minutes.
ReauthedEditorDep = Annotated[Editor, Depends(reauthed_editor)]
