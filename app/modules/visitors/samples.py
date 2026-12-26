"""Invented visitors for development. Nobody knows their password: "forgot
password" sets one."""

from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.fields import Phone
from app.core.schemas import Email, FullName, RequestModel
from app.modules.visitors.repository import VisitorRepository
from app.modules.visitors.schemas import Country


class SampleVisitor(RequestModel):
    id: UUID
    email: Email
    full_name: FullName
    phone: Phone
    country: Country


async def load_sample_visitor(
    session: AsyncSession, visitor: SampleVisitor, password_hash: str, created_at: datetime
) -> bool:
    """False if the visitor was loaded before, or someone uses the address."""
    repo = VisitorRepository(session)
    if await repo.by_id(visitor.id) is not None:
        return False
    made = await repo.insert_if_absent(
        **visitor.model_dump(),
        password_hash=password_hash,
        email_verified_at=created_at,
        terms_version="sample",
        terms_accepted_at=created_at,
        created_at=created_at,
        updated_at=created_at,
    )
    return made is not None
