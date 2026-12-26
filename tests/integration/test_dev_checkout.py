"""The test payment page for development. It pays through the real webhook."""

import re
import ssl
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from app.core.config import Environment, Settings
from app.dev.checkout import create_checkout_app, write_certificate
from tests.integration.booking_world import Traveller, Trip
from tests.integration.content_world import World


@pytest_asyncio.fixture
async def page(world: World, shared_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """A browser at the test provider, which reaches the API like any outsider."""
    settings = world.api.settings.model_copy(update={"app_env": Environment.DEVELOPMENT})
    transport = httpx.ASGITransport(app=shared_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as to_api:
        checkout = create_checkout_app(settings, to_api, world.api.clock)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=checkout)) as browser:
            yield browser


def test_only_in_development(migrated: Settings) -> None:
    for env in (Environment.TEST, Environment.STAGING, Environment.PRODUCTION):
        settings = migrated.model_copy(update={"app_env": env})
        with pytest.raises(RuntimeError, match="development"):
            create_checkout_app(settings, httpx.AsyncClient())


async def test_the_page(trip: Trip, traveller: Traveller, page: httpx.AsyncClient) -> None:
    booking = await traveller.book(trip, 3)
    started = await traveller.pay(booking)
    shown = await page.get(started["redirectUrl"])
    assert shown.status_code == 200
    assert "Test payment page, no money moves" in shown.text
    assert booking["bookingNumber"] in shown.text
    assert "USD 3,750.00" in shown.text
    assert re.findall(r'<button name="(\w+)"', shown.text) == ["outcome"] * 4  # nothing for a card
    assert "<input" not in shown.text
    assert "default-src 'none'" in shown.headers["content-security-policy"]


@pytest.mark.parametrize(
    ("outcome", "payment", "booking_status"),
    [
        ("paid", "succeeded", "pending_confirmation"),
        ("failed", "failed", "pending_payment"),
        ("cancelled", "cancelled", "pending_payment"),
        ("pending", "pending", "pending_payment"),
    ],
)
async def test_each_button(  # noqa: PLR0913, PLR0917
    trip: Trip,
    traveller: Traveller,
    page: httpx.AsyncClient,
    outcome: str,
    payment: str,
    booking_status: str,
) -> None:
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    done = await page.post(started["redirectUrl"], data={"outcome": outcome})
    assert done.status_code == 303, done.text
    back = urlsplit(done.headers["location"])
    assert back.path == "/payments/return"
    assert parse_qs(back.query) == {
        "payment": [started["paymentId"]],
        "booking": [booking["bookingNumber"]],
        "status": [outcome],
    }
    after = await traveller.read(booking["bookingNumber"])
    assert (after["payments"][0]["status"], after["status"]) == (payment, booking_status)


async def test_a_changed_address(
    world: World, trip: Trip, traveller: Traveller, page: httpx.AsyncClient
) -> None:
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    url = started["redirectUrl"]
    details = parse_qs(urlsplit(url).query)["details"][0]
    changed = "A" + details[1:] if details[0] != "A" else "B" + details[1:]
    for bad in (
        url.replace(details[:20], changed[:20]),
        url[:-1] + ("0" if url[-1] != "0" else "1"),
        url.split("&")[0],
        url.split("?")[0],
    ):
        assert (await page.get(bad)).status_code == 400
        assert (await page.post(bad, data={"outcome": "paid"})).status_code == 400
    assert (await page.post(url, data={"outcome": "free"})).status_code == 422
    assert (await traveller.read(booking["bookingNumber"]))["status"] == "pending_payment"


async def test_the_api_refuses(
    world: World, trip: Trip, traveller: Traveller, page: httpx.AsyncClient
) -> None:
    started = await traveller.pay(await traveller.book(trip))
    transport = httpx.MockTransport(lambda _: httpx.Response(401))
    settings = world.api.settings.model_copy(update={"app_env": Environment.DEVELOPMENT})
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as to_api:
        checkout = create_checkout_app(settings, to_api, world.api.clock)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=checkout)) as browser:
            answer = await browser.post(started["redirectUrl"], data={"outcome": "paid"})
    assert answer.status_code == 502
    assert "401" in answer.text


def test_the_certificate(tmp_path: Path) -> None:
    certificate, key = write_certificate(tmp_path, "checkout.localhost")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)
    assert key.stat().st_mode & 0o077 == 0
