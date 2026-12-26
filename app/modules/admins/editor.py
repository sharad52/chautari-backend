"""The superadmin behind a change, and where the request came from: what a service needs
to save the change and record it."""

from dataclasses import dataclass
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends

from app.core.bff import RequestMeta, RequestMetaDep
from app.modules.admins.models import AdminUser
from app.modules.admins.service import actor_of
from app.modules.admins.sessions import CurrentAdminDep, RecentReauthDep
from app.modules.audit.service import AuditService, Change


@dataclass(frozen=True)
class Editor:
    admin: AdminUser
    meta: RequestMeta

    @property
    def id(self) -> UUID:
        return self.admin.id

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
    return Editor(current.admin, meta)


async def reauthed_editor(current: RecentReauthDep, meta: RequestMetaDep) -> Editor:
    return Editor(current.admin, meta)


EditorDep = Annotated[Editor, Depends(editor)]
# For deleting and cancelling: the password was confirmed in the last minutes.
ReauthedEditorDep = Annotated[Editor, Depends(reauthed_editor)]
