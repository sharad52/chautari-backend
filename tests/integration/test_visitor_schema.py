"""Database constraints on the visitor tables (DS-02, VA-02, SS-01). Rules hold even
for writes that bypass the application, so these use raw SQL."""

import hashlib
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.db import Database
from app.core.ids import new_id
from app.modules.visitors.repository import VisitorRepository

INSERT_VISITOR = text(
    """
    INSERT INTO visitors (id, email, full_name, phone, country, password_hash, status,
                          terms_accepted_at, terms_version, created_at, updated_at)
    VALUES (:id, :email, 'Asha K', :phone, 'NP', :password_hash, :status,
            now(), '2026-12', now(), now())
    """
)


def visitor_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": new_id(),
        "email": "asha@example.com",
        "phone": "+9779800000000",
        "password_hash": "$argon2id$stub",
        "status": "active",
    }
    row.update(overrides)
    return row


async def _insert(db: Database, **overrides: Any) -> UUID:
    row = visitor_row(**overrides)
    async with db.engine.begin() as conn:
        await conn.execute(INSERT_VISITOR, row)
    visitor_id: UUID = row["id"]
    return visitor_id


async def test_uppercase_email_rejected_by_database(db: Database) -> None:
    with pytest.raises(IntegrityError, match="email_lowercase"):
        await _insert(db, email="Asha@Example.com")


async def test_duplicate_email_rejected(db: Database) -> None:
    await _insert(db)
    with pytest.raises(IntegrityError, match="uq_visitors_email"):
        await _insert(db)


async def test_active_visitor_needs_phone_and_password_hash(db: Database) -> None:
    with pytest.raises(IntegrityError, match="details_unless_deleted"):
        await _insert(db, phone=None)
    with pytest.raises(IntegrityError, match="details_unless_deleted"):
        await _insert(db, email="b@example.com", password_hash=None)


async def test_unknown_status_rejected(db: Database) -> None:
    with pytest.raises(IntegrityError, match="status_known"):
        await _insert(db, status="superadmin")


async def test_token_hash_must_be_32_bytes(db: Database) -> None:
    visitor_id = await _insert(db)
    session_id = new_id()
    async with db.engine.begin() as conn:
        await conn.execute(
            text(
                """
                INSERT INTO visitor_sessions (id, visitor_id, created_at, last_seen_at,
                                              absolute_expires_at, ip_prefix)
                VALUES (:id, :visitor_id, now(), now(), now() + interval '90 days',
                        '203.0.113.0/24')
                """
            ),
            {"id": session_id, "visitor_id": visitor_id},
        )
    insert_token = text(
        """
        INSERT INTO visitor_session_tokens (id, session_id, kind, token_hash, expires_at,
                                            created_at)
        VALUES (:id, :session_id, :kind, :hash, now() + interval '15 minutes', now())
        """
    )
    good = hashlib.sha256(b"x").digest()
    async with db.engine.begin() as conn:
        await conn.execute(
            insert_token, {"id": new_id(), "session_id": session_id, "kind": "access", "hash": good}
        )
    with pytest.raises(IntegrityError, match="token_hash_length"):
        async with db.engine.begin() as conn:
            await conn.execute(
                insert_token,
                {"id": new_id(), "session_id": session_id, "kind": "access", "hash": b"short"},
            )
    with pytest.raises(IntegrityError, match="kind_known"):
        async with db.engine.begin() as conn:
            await conn.execute(
                insert_token,
                {"id": new_id(), "session_id": session_id, "kind": "admin", "hash": good[::-1]},
            )


async def test_action_token_purpose_and_hash_checked(db: Database) -> None:
    visitor_id = await _insert(db)
    insert = text(
        """
        INSERT INTO visitor_action_tokens (id, visitor_id, purpose, token_hash, expires_at,
                                           created_at)
        VALUES (:id, :visitor_id, :purpose, :hash, now() + interval '1 day', now())
        """
    )
    with pytest.raises(IntegrityError, match="purpose_known"):
        async with db.engine.begin() as conn:
            await conn.execute(
                insert,
                {
                    "id": new_id(),
                    "visitor_id": visitor_id,
                    "purpose": "grant_admin",
                    "hash": hashlib.sha256(b"y").digest(),
                },
            )


async def test_insert_if_absent_returns_none_for_existing_email(db: Database) -> None:
    fields: dict[str, Any] = {
        "email": "asha@example.com",
        "full_name": "Asha K",
        "phone": "+9779800000000",
        "country": "NP",
        "password_hash": "$argon2id$stub",
        "terms_version": "2026-12",
    }
    async with db.sessionmaker() as session:
        repo = VisitorRepository(session)
        first = await repo.insert_if_absent(**fields)
        second = await repo.insert_if_absent(**fields)
        await session.commit()
    assert first is not None
    assert second is None
    async with db.sessionmaker() as session:
        found = await VisitorRepository(session).by_email("asha@example.com")
    assert found is not None
    assert found.id == first
    assert found.status == "active"
    assert found.email_verified_at is None
