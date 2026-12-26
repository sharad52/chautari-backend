"""A test payment provider: `chautari dev:checkout`. Development only (PY-09).

It stands where the real provider will stand: another program, on another address, that
knows only what the checkout address says and what it can send to the webhook. It has no
database, no service token and no field for a card.
"""

import html
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import FastAPI, Form, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.clock import Clock, SystemClock
from app.core.config import Settings
from app.core.ids import new_id
from app.core.signing import sign
from app.modules.bookings.provider import SIGNATURE_HEADER, BadSignatureError, MockProvider

WEBHOOK_PATH = "/api/v1/payments/webhooks/mock"
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
}
BUTTONS = {
    "paid": "Pay",
    "failed": "Let the payment fail",
    "cancelled": "Cancel",
    "pending": "Leave it pending",
}
PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Test payment</title>
<meta name="viewport" content="width=device-width">
<style>body{{font:1rem/1.5 system-ui;max-width:26rem;margin:3rem auto;padding:0 1rem}}
button{{display:block;width:100%;margin:.5rem 0;padding:.6rem;font:inherit}}</style></head>
<body><h1>Test payment page, no money moves</h1>{body}</body></html>"""

Details = Annotated[str, Query(max_length=4000)]
Signature = Annotated[str, Query(max_length=200)]


def _page(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(PAGE.format(body=body), status_code=status, headers=HEADERS)


def create_checkout_app(
    settings: Settings, api: httpx.AsyncClient, clock: Clock | None = None
) -> FastAPI:
    if not settings.is_development:
        msg = f"The test provider runs in development only, not with {settings.app_env.value}."
        raise RuntimeError(msg)
    clock = clock or SystemClock()
    provider = MockProvider(settings, clock)
    app = FastAPI(title="Test payment provider", docs_url=None, redoc_url=None, openapi_url=None)

    def refused() -> Response:
        return _page("<p>This payment address is not valid.</p>", 400)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/pay")
    async def show(details: Details = "", signature: Signature = "") -> Response:
        try:
            checkout = provider.read_checkout(details, signature)
        except BadSignatureError:
            return refused()
        amount = f"{checkout['currency']} {checkout['amount'] / 100:,.2f}"
        buttons = "".join(
            f'<button name="outcome" value="{value}">{label}</button>'
            for value, label in BUTTONS.items()
        )
        number = html.escape(checkout["bookingNumber"])
        return _page(
            f"<p>Booking {number}: <strong>{html.escape(amount)}</strong></p>"
            f'<form method="post">{buttons}</form>'
        )

    @app.post("/pay")
    async def finish(
        outcome: Annotated[Literal["paid", "failed", "cancelled", "pending"], Form()],
        details: Details = "",
        signature: Signature = "",
    ) -> Response:
        try:
            checkout = provider.read_checkout(details, signature)
        except BadSignatureError:
            return refused()
        try:
            answer = await api.post(WEBHOOK_PATH, **_webhook(checkout, outcome))
        except httpx.HTTPError as error:
            return _page(f"<p>The API does not answer: {type(error).__name__}.</p>", 502)
        if answer.status_code != httpx.codes.NO_CONTENT:
            return _page(f"<p>The API refused the webhook: {answer.status_code}.</p>", 502)
        # Like real providers, the return address carries a status anyone can change.
        back = f"{checkout['returnUrl']}&{urlencode({'status': outcome})}"
        return RedirectResponse(back, status_code=303, headers=HEADERS)

    def _webhook(checkout: dict[str, Any], outcome: str) -> dict[str, Any]:
        message = {
            "id": f"evt_{new_id().hex}",
            "paymentId": checkout["paymentId"],
            "reference": checkout["reference"],
            "outcome": outcome,
            "amount": checkout["amount"],
            "currency": checkout["currency"],
        }
        body = json.dumps(message).encode()
        headers = {
            SIGNATURE_HEADER: sign(provider.secret, body, clock.now()),
            "Content-Type": "application/json",
        }
        return {"content": body, "headers": headers}

    return app


def write_certificate(folder: Path, host: str) -> tuple[Path, Path]:
    """A new self-signed certificate for this host: browsers warn once. The key stays in
    `folder` and is made again at every start."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=90))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    certificate_file, key_file = folder / "checkout.crt", folder / "checkout.key"
    certificate_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_file.touch(mode=0o600)
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return certificate_file, key_file
