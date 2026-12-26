"""How other modules reach a visitor."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.visitors.repository import VisitorRepository


@dataclass(frozen=True)
class Contact:
    email: str
    name: str


async def visitor_contact(session: AsyncSession, visitor_id: UUID) -> Contact | None:
    """None if the account was deleted: then there is no address any more."""
    visitor = await VisitorRepository(session).by_id(visitor_id)
    if visitor is None or visitor.deleted_at is not None:
        return None
    return Contact(visitor.email, visitor.full_name)
