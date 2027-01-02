"""Authenticated encryption for AI provider credentials at rest."""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import reveal_secret, settings


class AICredentialError(ValueError):
    pass


def _key() -> bytes:
    raw = reveal_secret(settings.ai_credentials_encryption_key).strip()
    if not raw:
        raise AICredentialError("AI_CREDENTIALS_ENCRYPTION_KEY is required for provider keys")
    try:
        key = base64.urlsafe_b64decode(raw.encode("ascii"))
    except (ValueError, UnicodeEncodeError, binascii.Error) as exc:
        raise AICredentialError("AI_CREDENTIALS_ENCRYPTION_KEY must be URL-safe base64") from exc
    if len(key) != 32:
        raise AICredentialError("AI_CREDENTIALS_ENCRYPTION_KEY must decode to exactly 32 bytes")
    return key


def encrypt_provider_key(value: str, *, context: str) -> bytes:
    if not isinstance(value, str) or not 1 <= len(value) <= 8192:
        raise AICredentialError("Provider API key must contain 1-8192 characters")
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(_key()).encrypt(nonce, value.encode(), context.encode())


def decrypt_provider_key(ciphertext: bytes, *, context: str) -> str:
    if not isinstance(ciphertext, (bytes, bytearray)) or len(ciphertext) < 29:
        raise AICredentialError("Stored provider key is malformed")
    try:
        return AESGCM(_key()).decrypt(bytes(ciphertext[:12]), bytes(ciphertext[12:]), context.encode()).decode()
    except Exception as exc:
        raise AICredentialError("Stored provider key cannot be decrypted") from exc


def provider_key_fingerprint(value: str) -> str:
    return hmac.new(_key(), value.encode(), hashlib.sha256).hexdigest()
