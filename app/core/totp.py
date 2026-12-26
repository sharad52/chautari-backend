"""Time-based one-time codes (RFC 6238): SHA-1, 6 digits, 30 seconds, as authenticator
apps expect. The caller stores the matched step and refuses it, and older ones, next time.
"""

import base64
import hashlib
import hmac
import secrets
from datetime import datetime
from urllib.parse import quote

ISSUER = "himalayanstoriestrek"
SECRET_BYTES = 20
STEP_SECONDS = 30
DRIFT_STEPS = 1


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode()


def code_at(secret: str, step: int) -> str:
    mac = hmac.new(base64.b32decode(secret), step.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    number = int.from_bytes(mac[offset : offset + 4], "big") & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def matching_step(secret: str, code: str, now: datetime) -> int | None:
    """The time step `code` belongs to, at most one step from now, or None."""
    current = int(now.timestamp()) // STEP_SECONDS
    found = None
    for step in range(current - DRIFT_STEPS, current + DRIFT_STEPS + 1):
        if hmac.compare_digest(code_at(secret, step).encode(), code.encode()):
            found = step
    return found


def uri(secret: str, email: str) -> str:
    """What the QR code holds."""
    return (
        f"otpauth://totp/{ISSUER}:{quote(email, safe='')}?secret={secret}"
        f"&issuer={ISSUER}&algorithm=SHA1&digits=6&period={STEP_SECONDS}"
    )
