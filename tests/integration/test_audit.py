"""The append-only audit log (AU-01, AU-03)."""

from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.bff import RequestMeta
from app.core.db import Database
from app.core.ids import new_id
from app.modules.audit.service import SYSTEM, Actor, AuditService, Change
from tests.helpers import FakeClock

META = RequestMeta(client_ip="203.0.113.9", user_agent="Mozilla/5.0", request_id="req-1")


async def entries(db: Database) -> list[dict[str, Any]]:
    async with db.engine.connect() as conn:
        result = await conn.execute(text("SELECT * FROM audit_logs ORDER BY id"))
        return [dict(row) for row in result.mappings()]


async def record(db: Database, clock: FakeClock, **overrides: Any) -> None:
    values: dict[str, Any] = {"actor": SYSTEM, "action": "admin.login", "outcome": "success"}
    values |= {"meta": META} | overrides
    async with db.sessionmaker() as session:
        await AuditService(session, clock).record(**values)
        await session.commit()


async def test_entry_stores_every_contract_field(db: Database) -> None:
    clock, admin_id, page_id = FakeClock(), new_id(), new_id()
    await record(
        db,
        clock,
        actor=Actor("admin", admin_id, "Maya Rai"),
        action="page.update",
        entity=("page", str(page_id)),
        changes=[Change("title", "Old", "New"), Change("seo.id", None, page_id)],
    )
    (row,) = await entries(db)
    assert row.pop("id")
    assert row == {
        "at": clock.now(),
        "actor_type": "admin",
        "actor_id": admin_id,
        "actor_label": "Maya Rai",
        "action": "page.update",
        "entity_type": "page",
        "entity_id": str(page_id),
        "changes": [
            {"path": "title", "from": "Old", "to": "New"},
            {"path": "seo.id", "from": None, "to": str(page_id)},
        ],
        "ip_prefix": "203.0.113.0/24",
        "user_agent": "Mozilla/5.0",
        "request_id": "req-1",
        "outcome": "success",
    }


async def test_entry_without_a_request_still_has_a_request_id(db: Database) -> None:
    await record(db, FakeClock(), meta=None)
    (row,) = await entries(db)
    assert row["request_id"]
    assert (row["actor_type"], row["actor_id"], row["actor_label"]) == ("system", None, "System")
    assert (row["ip_prefix"], row["user_agent"], row["entity_type"]) == (None, None, None)


@pytest.mark.parametrize(
    "path",
    [
        "password",
        "newPassword",
        "mfa.recoveryCodes",
        "access_token",
        "totpSecret",
        "contactEmail",
        "contact.phone",
        "travellers.0.passportNumber",
        "internalNotes",
        "address.line1",
    ],
)
async def test_sensitive_changes_are_stored_without_values(db: Database, path: str) -> None:
    await record(db, FakeClock(), changes=[Change(path, "before", "after")])
    (row,) = await entries(db)
    assert row["changes"] == [{"path": path, "redacted": True}]


async def test_entry_disappears_with_a_rolled_back_transaction(db: Database) -> None:
    async with db.sessionmaker() as session:
        await AuditService(session, FakeClock()).record(SYSTEM, "x", "success", meta=META)
        await session.rollback()
    assert await entries(db) == []


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_logs SET outcome = 'failure'",
        "DELETE FROM audit_logs",
        "TRUNCATE audit_logs",
    ],
)
async def test_update_truncate_and_recent_delete_are_refused_by_the_database(
    db: Database, statement: str
) -> None:
    await record(db, FakeClock())
    with pytest.raises(DBAPIError, match="append-only"):
        async with db.engine.begin() as conn:
            await conn.execute(text(statement))
    (row,) = await entries(db)
    assert row["outcome"] == "success"


async def test_delete_after_one_year_is_allowed(db: Database) -> None:
    async with db.engine.connect() as conn:
        now = await conn.scalar(text("SELECT now()"))
    assert now is not None
    await record(db, FakeClock(now - timedelta(days=367)))
    async with db.engine.begin() as conn:
        await conn.execute(text("DELETE FROM audit_logs"))
    assert await entries(db) == []
