"""Recording and reading who did what (AU-02, AU-03, AU-05). Every module calls
`AuditService.record`.

An entry joins the caller's transaction, so a change and its entry are saved
together or not at all. To record a failure, commit before raising the error.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic_core import to_jsonable_python
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.bff import RequestMeta
from app.core.clock import Clock
from app.core.errors import NotFoundError
from app.core.ids import new_id
from app.core.security import ip_prefix
from app.modules.audit.models import AuditLog
from app.modules.audit.repository import AuditRepository
from app.modules.audit.schemas import AuditFilters

MAX_STORED_TEXT = 500
_BOOKKEEPING = frozenset(
    {"version", "updatedAt", "updatedBy", "publishedAt", "status", "usedBy", "seatsLeft"}
)
_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")
# Secrets and personal data (F§13): stored as "changed", without the values.
_SENSITIVE_WORDS = frozenset(
    word + plural
    for word in [
        "password",
        "code",
        "token",
        "secret",
        "otp",
        "email",
        "phone",
        "passport",
        "card",
        "note",
        "reason",
        "traveller",
        "totp",
        "mobile",
        "whatsapp",
        "cvv",
        "pin",
        "licence",
    ]
    for plural in ("", "s")
) | {"address", "addresses"}


def _is_sensitive(name: str) -> bool:
    return any(word.lower() in _SENSITIVE_WORDS for word in _WORD.findall(name))


def _holds_sensitive(value: Any) -> bool:
    """Whether a JSON value has a sensitive field at any depth."""
    if isinstance(value, dict):
        return any(_is_sensitive(key) or _holds_sensitive(item) for key, item in value.items())
    return isinstance(value, list) and any(_holds_sensitive(item) for item in value)


@dataclass(frozen=True)
class Actor:
    """Who acted. The label is a name, "Visitor" or "System", never an email address."""

    type: Literal["admin", "visitor", "system"]
    id: UUID | None
    label: str


SYSTEM = Actor("system", None, "System")


@dataclass(frozen=True)
class Change:
    path: str
    old: Any = None
    new: Any = None

    def stored(self) -> dict[str, Any]:
        old, new = to_jsonable_python(self.old), to_jsonable_python(self.new)
        if _is_sensitive(self.path) or _holds_sensitive([old, new]):
            return {"path": self.path, "redacted": True}
        return {"path": self.path, "from": old, "to": new}


def _short(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_STORED_TEXT:
        return value[:MAX_STORED_TEXT] + "…"
    if isinstance(value, dict):
        return {key: _short(item) for key, item in value.items()}
    return [_short(item) for item in value] if isinstance(value, list) else value


def changes_between(before: dict[str, Any], after: dict[str, Any]) -> list[Change]:
    """One change per top-level JSON field that differs. Long texts are cut; what every
    save changes, or what is worked out, is left out."""
    return [
        Change(name, _short(before.get(name)), _short(after.get(name)))
        for name in after
        if name not in _BOOKKEEPING and before.get(name) != after[name]
    ]


class AuditService:
    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self.repo = AuditRepository(session)
        self.clock = clock

    async def record(  # noqa: PLR0913  # one argument per part of an entry
        self,
        actor: Actor,
        action: str,
        outcome: Literal["success", "failure"],
        *,
        meta: RequestMeta | None,
        entity: tuple[str, str | None] | None = None,
        changes: Sequence[Change] = (),
    ) -> None:
        """Add an entry to the caller's transaction. `meta` is None for commands."""
        entity_type, entity_id = entity or (None, None)
        await self.repo.add(
            AuditLog(
                id=new_id(),
                at=self.clock.now(),
                actor_type=actor.type,
                actor_id=actor.id,
                actor_label=actor.label,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                changes=[change.stored() for change in changes],
                ip_prefix=ip_prefix(meta.client_ip) if meta else None,
                user_agent=meta.user_agent if meta else None,
                request_id=(meta.request_id if meta else None) or str(new_id()),
                outcome=outcome,
            )
        )

    async def list(self, filters: AuditFilters) -> tuple[list[AuditLog], int]:
        return await self.repo.page(filters)

    async def get(self, entry_id: UUID) -> AuditLog:
        entry = await self.repo.by_id(entry_id)
        if entry is None:
            raise NotFoundError
        return entry

    async def delete_expired(self, batch: int = 1000) -> int:
        """Delete entries older than one year, each batch in its own transaction."""
        total = 0
        while True:
            deleted = await self.repo.delete_expired(batch)
            await self.repo.session.commit()
            total += deleted
            if deleted < batch:
                return total
