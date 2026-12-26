"""The accounts of the frontend's end-to-end tests (tests/e2e/accounts.py)."""

import pytest
from sqlalchemy import func, select

from app.core import totp
from app.modules.admins.models import AdminUser
from app.modules.visitors.models import Visitor
from tests.e2e import accounts
from tests.integration.conftest import Api

pytestmark = pytest.mark.integration


async def add(api: Api, name: str = accounts.DATABASE) -> None:
    async with api.db.sessionmaker() as session:
        await accounts.add_accounts(session, api.services, api.settings, database=name)
        await session.commit()


async def test_the_accounts_can_sign_in(api: Api) -> None:
    await add(api)
    for email in (
        "visitor@e2e.example.com",
        "visitor-0-desktop@e2e.example.com",
        "visitor-29-mobile@e2e.example.com",
    ):
        body = {"email": email, "password": accounts.VISITOR_PASSWORD}
        answer = await api.client.post("/api/v1/auth/login", json=body)
        assert answer.status_code == 200, answer.text

    auth = "/api/v1/admin/auth"
    step = int(api.clock.now().timestamp()) // 30
    for email in (
        "owner@e2e.example.com",
        "owner-0-desktop@e2e.example.com",
        "owner-39-mobile@e2e.example.com",
    ):
        body = {"email": email, "password": accounts.ADMIN_PASSWORD}
        token = (await api.client.post(f"{auth}/login", json=body)).json()["mfaToken"]
        code = totp.code_at(accounts.ADMIN_SECRET, step)
        verified = await api.client.post(
            f"{auth}/mfa/verify", json={"mfaToken": token, "code": code}
        )
        assert verified.status_code == 200, verified.text

    body = {"email": "enrol-mobile@e2e.example.com", "password": accounts.ADMIN_PASSWORD}
    waiting = (await api.client.post(f"{auth}/login", json=body)).json()
    assert waiting["enrolmentRequired"] is True


async def test_there_is_one_account_for_every_test(api: Api) -> None:
    await add(api)
    async with api.db.sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(Visitor)) == 61
        assert await session.scalar(select(func.count()).select_from(AdminUser)) == 83


async def test_it_refuses_another_database(api: Api) -> None:
    with pytest.raises(RuntimeError, match="only"):
        await add(api, "treking_site_test_db")
    async with api.db.sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(AdminUser)) == 0
