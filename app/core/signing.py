"""Signed messages between servers: `t=<unix time>,v1=<HMAC-SHA256 of "time.body">`.

The signature covers the exact bytes and the time, so a message cannot be changed, and
an old one cannot be sent again after a few minutes.
"""

import hashlib
import hmac
import re
from datetime import datetime

TOLERANCE_S = 300
_HEADER = re.compile(r"t=([0-9]{1,12}),v1=([0-9a-f]{64})")


def mac(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def sign(secret: str, body: bytes, now: datetime) -> str:
    sent = int(now.timestamp())
    return f"t={sent},v1={mac(secret, b'%d.' % sent + body)}"


def is_signed(secret: str, header: str | None, body: bytes, now: datetime) -> bool:
    found = _HEADER.fullmatch(header or "")
    if not secret or found is None:
        return False
    sent = int(found[1])
    if abs(now.timestamp() - sent) > TOLERANCE_S:
        return False
    return hmac.compare_digest(mac(secret, b"%d." % sent + body), found[2])
