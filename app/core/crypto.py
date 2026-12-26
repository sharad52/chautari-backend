"""Encryption at rest for the few secrets the server must read back (SA-04)."""

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr


class DecryptionError(Exception):
    """The value was not encrypted with this key: MFA_ENCRYPTION_KEY probably changed."""


class KeyNotUsableError(Exception):
    def __init__(self) -> None:
        super().__init__("MFA_ENCRYPTION_KEY is not a Fernet key: see .env.example")


def _fernet(key: SecretStr) -> Fernet:
    try:
        return Fernet(key.get_secret_value())
    except ValueError:
        raise KeyNotUsableError from None


def encrypt(key: SecretStr, value: str) -> bytes:
    return _fernet(key).encrypt(value.encode())


def decrypt(key: SecretStr, value: bytes) -> str:
    try:
        return _fernet(key).decrypt(value).decode()
    except InvalidToken as exc:
        raise DecryptionError from exc
