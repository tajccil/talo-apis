import pytest

from app.integrations.core import crypto
from app.integrations.core.crypto import EncryptionError


def test_encrypt_decrypt_roundtrip(app):
    secret = "1//super-secret-refresh-token"
    ciphertext = crypto.encrypt(secret)
    assert ciphertext != secret
    assert crypto.decrypt(ciphertext) == secret


def test_decrypt_tampered_fails(app):
    ciphertext = crypto.encrypt("value")
    with pytest.raises(EncryptionError):
        crypto.decrypt(ciphertext + "tampered")


def test_generate_key_is_usable(app):
    key = crypto.generate_key()
    assert isinstance(key, str) and len(key) >= 32
