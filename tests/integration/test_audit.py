"""The append-only audit log (AU-01, AU-03)."""

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.bff import RequestMeta
from app.core.db import Database
from app.core.ids import new_id
from app.modules.audit.jobs import clean_audit_log
from app.modules.audit.repository import AuditRepository
from app.modules.audit.service import SYSTEM, Actor, AuditService, Change
from app.worker import CRON_JOBS, JOBS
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
        "otp",
        "cardNumber",
        "cancelReason",
        "leadTraveller.fullName",
        "travellers.0.fullName",
        "mfaTotp",
        "contact.whatsapp",
        "mobile",
        "cvv",
        "pin",
        "licenceNumber",
    ],
)
async def test_sensitive_changes_are_stored_without_values(db: Database, path: str) -> None:
    await record(db, FakeClock(), changes=[Change(path, "before", "after")])
    (row,) = await entries(db)
    assert row["changes"] == [{"path": path, "redacted": True}]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ({"hours": "9-5"}, {"hours": "9-5", "email": "maya@example.com"}),
        ({"phone": "+9779812345678"}, None),
        ([], [{"lead": {"passportNumber": "X1"}}]),
    ],
)
async def test_a_change_holding_a_sensitive_field_is_hidden_whole(
    db: Database, old: Any, new: Any
) -> None:
    await record(db, FakeClock(), changes=[Change("contact", old, new)])
    (row,) = await entries(db)
    assert row["changes"] == [{"path": "contact", "redacted": True}]


async def test_ordinary_objects_keep_their_values(db: Database) -> None:
    days = {"typical": [{"min": 5, "max": 9}]}
    await record(db, FakeClock(), changes=[Change("days", None, days)])
    (row,) = await entries(db)
    assert row["changes"] == [{"path": "days", "from": None, "to": days}]


async def test_ordinary_fields_keep_their_values(db: Database) -> None:
    changes = [Change(path, 1, 2) for path in ("title", "cardinality", "reasonable")]
    await record(db, FakeClock(), changes=changes)
    (row,) = await entries(db)
    assert [change["to"] for change in row["changes"]] == [2, 2, 2]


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


async def record_aged(db: Database, *days: int) -> None:
    """The clean-up and the trigger use the database's clock, so ages count from it."""
    async with db.engine.connect() as conn:
        now = await conn.scalar(text("SELECT now()"))
    assert now is not None
    for age in days:
        await record(db, FakeClock(now - timedelta(days=age)), action=f"age.{age}")


async def clean_up(db: Database, batch: int = 1000) -> int:
    async with db.sessionmaker() as session:
        return await AuditService(session, FakeClock()).delete_expired(batch)


async def test_clean_up_deletes_only_entries_older_than_a_year(db: Database) -> None:
    await record_aged(db, 800, 367, 364, 0)
    assert await clean_up(db) == 2
    assert [row["action"] for row in await entries(db)] == ["age.364", "age.0"]
    assert await clean_up(db) == 0


async def test_clean_up_works_in_batches(db: Database) -> None:
    await record_aged(db, 400, 401, 402, 403, 404, 10)
    assert await clean_up(db, batch=2) == 5
    assert [row["action"] for row in await entries(db)] == ["age.10"]


async def test_a_clean_up_that_stops_halfway_keeps_what_it_did(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await record_aged(db, 400, 401, 402)
    real, calls = AuditRepository.delete_expired, 0

    async def fails_the_second_time(self: AuditRepository, limit: int) -> int:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ConnectionError
        return await real(self, limit)

    monkeypatch.setattr(AuditRepository, "delete_expired", fails_the_second_time)
    with pytest.raises(ConnectionError):
        await clean_up(db, batch=2)
    assert [row["action"] for row in await entries(db)] == ["age.400"]


async def test_two_clean_ups_at_once_do_not_fail(db: Database) -> None:
    """One is stopped in the middle, holding its rows; the other neither waits nor fails."""
    await record_aged(db, 400, 401, 402)
    async with db.engine.connect() as conn:
        await conn.execute(text("SELECT id FROM audit_logs WHERE action = 'age.402' FOR UPDATE"))
        assert await asyncio.wait_for(clean_up(db), timeout=5) == 2
        await conn.rollback()
    assert [row["action"] for row in await entries(db)] == ["age.402"]
    assert await clean_up(db) == 1


async def test_the_worker_runs_the_clean_up_daily(db: Database) -> None:
    (job,) = [cron for cron in CRON_JOBS if cron.function is clean_audit_log]
    assert job.cron == "15 20 * * *"  # 02:00 in Nepal
    assert clean_audit_log in JOBS
    await record_aged(db, 400)
    context: Any = {"db": db}
    assert await clean_audit_log(context) == 1
    assert await entries(db) == []
