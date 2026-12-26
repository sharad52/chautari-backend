"""Opaque tokens, their hashes, and network prefixes (SS-02, DS-01, D9).

Tokens are a recognisable prefix plus 256 random bits. Only their SHA-256 hash is
stored. A rotated token pair is derived with HMAC from the token it replaces, so
a retry inside the grace window can recompute the same pair without the server
ever keeping a raw token.
"""

import base64
import hashlib
import hmac
import ipaddress
import secrets
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pydantic import SecretStr

TOKEN_BYTES = 32


class TokenPrefix(StrEnum):
    VISITOR_ACCESS = "hst_va_"
    VISITOR_REFRESH = "hst_vr_"
    ADMIN_ACCESS = "hst_aa_"
    ADMIN_REFRESH = "hst_ar_"
    ADMIN_CHALLENGE = "hst_am_"
    VERIFY_EMAIL = "hst_ve_"
    RESET_PASSWORD = "hst_vp_"  # noqa: S105  # a token prefix, not a password


@dataclass(frozen=True)
class IssuedTokens:
    """A new token pair, raw: it goes to the client and is never stored."""

    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def new_token(prefix: TokenPrefix) -> str:
    return prefix.value + _b64(secrets.token_bytes(TOKEN_BYTES))


def hash_token(token: str) -> bytes:
    # JSON can carry half a surrogate pair, which plain UTF-8 refuses with an error.
    return hashlib.sha256(token.encode(errors="surrogatepass")).digest()


def derive_token(key: SecretStr, parent: str, label: str, prefix: TokenPrefix) -> str:
    """A token only the holder of `parent` and the server key can recompute."""
    mac = hmac.new(key.get_secret_value().encode(), f"{label}:{parent}".encode(), hashlib.sha256)
    return prefix.value + _b64(mac.digest())


def keyed_hash(key: SecretStr, label: str, value: str) -> bytes:
    """For secrets too short for a plain hash: guessing them needs the server key too."""
    return hmac.new(
        key.get_secret_value().encode(), f"{label}:{value}".encode(), hashlib.sha256
    ).digest()


def secrets_equal(a: bytes | str, b: bytes | str) -> bool:
    left = a.encode() if isinstance(a, str) else a
    right = b.encode() if isinstance(b, str) else b
    return hmac.compare_digest(left, right)


def ip_prefix(ip: str) -> str:
    """The network an address belongs to: IPv4 /24, IPv6 /48 (audit logs, limits)."""
    address = ipaddress.ip_address(ip)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    bits = 24 if address.version == 4 else 48
    return str(ipaddress.ip_network(f"{address}/{bits}", strict=False))


def client_network(ip: str) -> str:
    """What one customer controls, for per-IP limits: an IPv4 address or an IPv6 /64."""
    address = ipaddress.ip_address(ip)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    bits = 32 if address.version == 4 else 64
    return str(ipaddress.ip_network(f"{address}/{bits}", strict=False))
