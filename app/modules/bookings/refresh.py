"""Ask the frontend to make the pages again that show how many seats are left (CI-10).

Switched off until `REVALIDATE_URL` is set. The call goes through the outbox, so a
frontend that is down never affects a booking and is asked again later. It is signed like
a webhook: `X-Signature: t=<seconds>,v1=<HMAC of "seconds.body">`.
"""

import json
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.outbox import OutboxContext, add_outbox_message, register_handler
from app.core.signing import sign
from app.modules.catalog.seats import SeatService

REFRESH_PAGES = "booking.refresh_pages"
TIMEOUT_S = 3.0


def new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT_S)


async def refresh_pages_of(session: AsyncSession, departure_id: UUID) -> None:
    """In the caller's transaction."""
    await add_outbox_message(session, REFRESH_PAGES, {"departure_id": str(departure_id)})


async def refresh_pages(ctx: OutboxContext, payload: dict[str, str]) -> None:
    url = ctx.settings.revalidate_url
    if not url:
        return
    seats = SeatService(ctx.session, ctx.clock)
    paths = await seats.pages(UUID(payload["departure_id"]))
    if not paths:
        return
    body = json.dumps({"paths": paths}).encode()
    secret = ctx.settings.revalidate_secret.get_secret_value()
    headers = {
        "Content-Type": "application/json",
        "X-Signature": sign(secret, body, ctx.clock.now()),
    }
    async with new_client() as client:
        answer = await client.post(url, content=body, headers=headers)
    if not answer.is_success:  # a redirect as well: the address in the settings is wrong
        msg = f"the frontend answered {answer.status_code}"
        raise RuntimeError(msg)


register_handler(REFRESH_PAGES, refresh_pages, can_wait=True)
