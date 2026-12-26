"""How other modules reach the superadmins."""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.admins.repository import AdminRepository


@dataclass(frozen=True)
class AdminContact:
    email: str
    name: str


async def active_admin_ids(session: AsyncSession) -> Sequence[UUID]:
    return await AdminRepository(session).active_ids()


async def admin_contact(session: AsyncSession, admin_id: UUID) -> AdminContact | None:
    """None if the account is no longer active."""
    admin = await AdminRepository(session).by_id(admin_id)
    if admin is None or admin.status != "active":
        return None
    return AdminContact(admin.email, admin.name)
