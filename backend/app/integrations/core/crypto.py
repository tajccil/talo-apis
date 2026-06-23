"""Symmetric encryption for secrets at rest (Google refresh tokens).

Uses Fernet (AES-128-CBC + HMAC). The key comes only from
GOOGLE_TOKEN_ENCRYPTION_KEY and never leaves the backend. Refresh tokens are
encrypted before they touch the database and decrypted only in-process when a
new access token must be minted.
"""
from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app


class EncryptionError(RuntimeError):
    pass


def generate_key() -> str:
    """Generate a new Fernet key (use to populate GOOGLE_TOKEN_ENCRYPTION_KEY)."""
    return Fernet.generate_key().decode("utf-8")


def _cipher() -> Fernet:
    key = current_app.config.get("GOOGLE_TOKEN_ENCRYPTION_KEY")
    if not key:
        raise EncryptionError(
            "GOOGLE_TOKEN_ENCRYPTION_KEY is not set. Generate one with "
            "`python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\"`."
        )
    try:
        return Fernet(key if isinstance(key, bytes) else key.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise EncryptionError(
            "GOOGLE_TOKEN_ENCRYPTION_KEY is not a valid Fernet key (must be 32 "
            "url-safe base64-encoded bytes)."
        ) from exc


def encrypt(plaintext: str) -> str:
    if plaintext is None:
        raise EncryptionError("Cannot encrypt None.")
    return _cipher().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt(ciphertext: str) -> str:
    try:
        return _cipher().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise EncryptionError("Failed to decrypt secret (wrong key or corrupt data).") from exc
