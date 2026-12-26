"""Visitor sessions against real PostgreSQL with a hand-moved clock (SS-02, SS-03, SS-05,
SS-08..SS-11)."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select, text

from app.core.bff import RequestMeta
from app.core.config import Settings
from app.core.db import Database
from app.core.errors import AppError, ErrorCode
from app.core.security import IssuedTokens
from app.modules.visitors.models import Visitor, VisitorSessionToken
from app.modules.visitors.repository import VisitorRepository
from app.modules.visitors.sessions import CurrentVisitor, SessionService
from tests.helpers import FakeClock

META = RequestMeta(client_ip="203.0.113.9", user_agent="Firefox/140")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
async def visitor_id(db: Database) -> UUID:
    async with db.sessionmaker() as session:
        new = await VisitorRepository(session).insert_if_absent(
            email="asha@example.com",
            full_name="Asha K",
            phone="+9779800000000",
            country="NP",
            password_hash="$argon2id$stub",
            terms_version="2026-12",
        )
        await session.commit()
    assert new is not None
    return new


async def run(
    db: Database,
    settings: Settings,
    clock: FakeClock,
    action: Callable[[SessionService], Awaitable[Any]],
) -> Any:
    """One request: a fresh database session, the action, then commit."""
    async with db.sessionmaker() as session:
        service = SessionService(VisitorRepository(session), settings, clock)
        result = await action(service)
        await session.commit()
        return result


async def login(
    db: Database, settings: Settings, clock: FakeClock, visitor_id: UUID
) -> IssuedTokens:
    async def create(service: SessionService) -> IssuedTokens:
        visitor = await service.repo.by_id(visitor_id)
        assert visitor is not None
        _, tokens = await service.create(visitor, META)
        return tokens

    tokens: IssuedTokens = await run(db, settings, clock, create)
    return tokens


async def authenticate(
    db: Database, settings: Settings, clock: FakeClock, token: str
) -> CurrentVisitor:
    current: CurrentVisitor = await run(db, settings, clock, lambda s: s.authenticate(token))
    return current


async def rotate(db: Database, settings: Settings, clock: FakeClock, token: str) -> IssuedTokens:
    tokens: IssuedTokens = await run(db, settings, clock, lambda s: s.rotate(token))
    return tokens


async def expect_code(code: ErrorCode, awaitable: Awaitable[Any]) -> None:
    with pytest.raises(AppError) as caught:
        await awaitable
    assert caught.value.status == 401
    assert caught.value.error_code is code


async def test_new_session_has_prefixed_tokens_and_lifetimes(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    tokens = await login(db, migrated, clock, visitor_id)
    assert tokens.access_token.startswith("hst_va_")
    assert tokens.refresh_token.startswith("hst_vr_")
    assert tokens.access_expires_at == clock.now() + timedelta(minutes=15)
    assert tokens.refresh_expires_at == clock.now() + timedelta(days=30)


async def test_access_token_works_until_15_minutes(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    tokens = await login(db, migrated, clock, visitor_id)
    clock.advance(minutes=14, seconds=59)
    current = await authenticate(db, migrated, clock, tokens.access_token)
    assert current.visitor.id == visitor_id
    clock.advance(seconds=2)
    await expect_code(
        ErrorCode.SESSION_EXPIRED, authenticate(db, migrated, clock, tokens.access_token)
    )


async def test_unknown_token_is_unauthorized_not_expired(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    await login(db, migrated, clock, visitor_id)
    await expect_code(
        ErrorCode.UNAUTHORIZED, authenticate(db, migrated, clock, "hst_va_" + "x" * 43)
    )
    await expect_code(ErrorCode.UNAUTHORIZED, rotate(db, migrated, clock, "hst_vr_" + "x" * 43))


async def test_refresh_token_is_not_an_access_token(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    tokens = await login(db, migrated, clock, visitor_id)
    await expect_code(
        ErrorCode.UNAUTHORIZED, authenticate(db, migrated, clock, tokens.refresh_token)
    )
    await expect_code(ErrorCode.UNAUTHORIZED, rotate(db, migrated, clock, tokens.access_token))


async def test_rotation_returns_a_new_working_pair(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    first = await login(db, migrated, clock, visitor_id)
    clock.advance(minutes=20)
    second = await rotate(db, migrated, clock, first.refresh_token)
    assert second.access_token != first.access_token
    assert second.refresh_token != first.refresh_token
    assert (await authenticate(db, migrated, clock, second.access_token)).visitor.id == visitor_id


async def test_retry_within_30s_returns_identical_pair(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    first = await login(db, migrated, clock, visitor_id)
    second = await rotate(db, migrated, clock, first.refresh_token)
    clock.advance(seconds=30)
    again = await rotate(db, migrated, clock, first.refresh_token)
    assert again == second
    assert (await authenticate(db, migrated, clock, second.access_token)).visitor.id == visitor_id


async def test_reuse_after_30s_revokes_family(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    first = await login(db, migrated, clock, visitor_id)
    second = await rotate(db, migrated, clock, first.refresh_token)
    clock.advance(seconds=31)
    await expect_code(ErrorCode.SESSION_EXPIRED, rotate(db, migrated, clock, first.refresh_token))
    # The whole family is gone, including the pair the reuse would have stolen.
    await expect_code(
        ErrorCode.SESSION_EXPIRED, authenticate(db, migrated, clock, second.access_token)
    )
    await expect_code(ErrorCode.SESSION_EXPIRED, rotate(db, migrated, clock, second.refresh_token))


async def test_parallel_rotation_same_token_gives_same_pair(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    first = await login(db, migrated, clock, visitor_id)
    results = await asyncio.gather(
        rotate(db, migrated, clock, first.refresh_token),
        rotate(db, migrated, clock, first.refresh_token),
    )
    assert results[0] == results[1]
    await authenticate(db, migrated, clock, results[0].access_token)


async def test_refresh_expiry_slides_but_never_passes_absolute(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    started = clock.now()
    tokens = await login(db, migrated, clock, visitor_id)
    for _ in range(3):  # days 29, 58, 87
        clock.advance(days=29)
        tokens = await rotate(db, migrated, clock, tokens.refresh_token)
    assert tokens.refresh_expires_at == started + timedelta(days=90)
    clock.advance(days=3, seconds=1)  # day 90 + 1 s
    await expect_code(ErrorCode.SESSION_EXPIRED, rotate(db, migrated, clock, tokens.refresh_token))


async def test_unused_refresh_token_expires_after_30_days(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    tokens = await login(db, migrated, clock, visitor_id)
    clock.advance(days=30, seconds=1)
    await expect_code(ErrorCode.SESSION_EXPIRED, rotate(db, migrated, clock, tokens.refresh_token))


async def _set_visitor(db: Database, visitor_id: UUID, sql: str) -> None:
    async with db.engine.begin() as conn:
        await conn.execute(text(sql), {"id": visitor_id})


async def test_disabled_visitor_token_is_session_expired(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    tokens = await login(db, migrated, clock, visitor_id)
    await _set_visitor(db, visitor_id, "UPDATE visitors SET status = 'disabled' WHERE id = :id")
    await expect_code(
        ErrorCode.SESSION_EXPIRED, authenticate(db, migrated, clock, tokens.access_token)
    )
    await expect_code(ErrorCode.SESSION_EXPIRED, rotate(db, migrated, clock, tokens.refresh_token))


async def test_deleted_visitor_token_is_session_expired(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    tokens = await login(db, migrated, clock, visitor_id)
    await _set_visitor(db, visitor_id, "UPDATE visitors SET deleted_at = now() WHERE id = :id")
    await expect_code(
        ErrorCode.SESSION_EXPIRED, authenticate(db, migrated, clock, tokens.access_token)
    )


async def test_revoke_all_keep_current(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    kept = await login(db, migrated, clock, visitor_id)
    other = await login(db, migrated, clock, visitor_id)
    current = await authenticate(db, migrated, clock, kept.access_token)
    await run(
        db,
        migrated,
        clock,
        lambda s: s.revoke_all(visitor_id, "password_change", keep=current.session_id),
    )
    await authenticate(db, migrated, clock, kept.access_token)
    await expect_code(
        ErrorCode.SESSION_EXPIRED, authenticate(db, migrated, clock, other.access_token)
    )


async def test_revoke_one_session(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    tokens = await login(db, migrated, clock, visitor_id)
    current = await authenticate(db, migrated, clock, tokens.access_token)
    await run(db, migrated, clock, lambda s: s.revoke(current.session_id, "logout"))
    await expect_code(
        ErrorCode.SESSION_EXPIRED, authenticate(db, migrated, clock, tokens.access_token)
    )
    await expect_code(ErrorCode.SESSION_EXPIRED, rotate(db, migrated, clock, tokens.refresh_token))


async def test_database_holds_no_raw_token(
    db: Database, migrated: Settings, clock: FakeClock, visitor_id: UUID
) -> None:
    first = await login(db, migrated, clock, visitor_id)
    second = await rotate(db, migrated, clock, first.refresh_token)
    raw = [t.encode() for t in (first.access_token, first.refresh_token, second.access_token)]
    async with db.sessionmaker() as session:
        hashes = list(await session.scalars(select(VisitorSessionToken.token_hash)))
        visitors = list(await session.scalars(select(Visitor)))
    assert len(hashes) == 4
    for value in hashes:
        assert all(token not in value for token in raw)
        assert len(value) == 32
    assert visitors
