"""Query and response bodies for /admin/audit-logs, matching docs/api/openapi.yaml."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field

from app.core.pagination import PageMetaOut, PageParams, SearchText
from app.core.schemas import ResponseModel, plain_line
from app.modules.audit.models import AuditLog

ActorType = Literal["admin", "visitor", "system"]
Outcome = Literal["success", "failure"]


class AuditFilters(PageParams):
    q: SearchText | None = None
    sort: Literal["-at"] = "-at"
    actor_type: ActorType | None = None
    outcome: Outcome | None = None
    action: Annotated[str, Field(max_length=60), plain_line(0)] | None = None
    entity_type: Annotated[str, Field(max_length=40), plain_line(0)] | None = None
    # A time without a zone is refused, not guessed.
    from_: AwareDatetime | None = Field(default=None, alias="from")
    to: AwareDatetime | None = None


class AuditActorOut(ResponseModel):
    type: ActorType
    id: UUID | None
    label: str


class AuditChangeOut(ResponseModel):
    """Either both values or `redacted`. Unset fields are left out of the response."""

    path: str
    from_: Any = Field(default=None, alias="from")
    to: Any = None
    redacted: bool = False


class AuditLogOut(ResponseModel):
    id: UUID
    at: datetime
    actor: AuditActorOut
    action: str
    entity_type: str | None
    entity_id: str | None
    changes: list[AuditChangeOut]
    ip_prefix: str | None
    user_agent: str | None
    request_id: str
    outcome: Outcome

    @classmethod
    def of(cls, entry: AuditLog) -> Self:
        actor = {"type": entry.actor_type, "id": entry.actor_id, "label": entry.actor_label}
        columns = {name: getattr(entry, name) for name in cls.model_fields if name != "actor"}
        return cls.model_validate(columns | {"actor": actor})


class AuditLogPageOut(PageMetaOut):
    items: list[AuditLogOut]
