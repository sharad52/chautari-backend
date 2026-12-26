"""Encryption at rest for the few secrets the server must read back (SA-04)."""

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr


class DecryptionError(Exception):
    """The value was not encrypted with this key: MFA_ENCRYPTION_KEY probably changed."""


def encrypt(key: SecretStr, value: str) -> bytes:
    return Fernet(key.get_secret_value()).encrypt(value.encode())


def decrypt(key: SecretStr, value: bytes) -> str:
    try:
        return Fernet(key.get_secret_value()).decrypt(value).decode()
    except InvalidToken as exc:
        raise DecryptionError from exc
