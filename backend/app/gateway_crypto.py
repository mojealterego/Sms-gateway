"""Authenticated encryption for gateway device credentials at rest."""
from __future__ import annotations

import base64
import binascii
import secrets

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .config import reveal_secret, settings


class GatewayCredentialError(ValueError):
    """Raised when the device credential encryption key is unavailable or invalid."""


def _encryption_key() -> bytes:
    raw = reveal_secret(settings.android_gateway_credentials_encryption_key).strip()
    if not raw:
        raise GatewayCredentialError(
            "ANDROID_GATEWAY_CREDENTIALS_ENCRYPTION_KEY is required to register Android devices"
        )
    try:
        key = base64.urlsafe_b64decode(raw.encode("ascii"))
    except (ValueError, UnicodeEncodeError, binascii.Error) as exc:
        raise GatewayCredentialError(
            "ANDROID_GATEWAY_CREDENTIALS_ENCRYPTION_KEY must be URL-safe base64"
        ) from exc
    if len(key) != 32:
        raise GatewayCredentialError(
            "ANDROID_GATEWAY_CREDENTIALS_ENCRYPTION_KEY must decode to exactly 32 bytes"
        )
    return key


def encrypt_device_secret(value: str, *, context: str) -> bytes:
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise GatewayCredentialError("Device secrets must contain 1-4096 characters")
    if not isinstance(context, str) or not context or len(context) > 128:
        raise GatewayCredentialError("Invalid credential encryption context")
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(_encryption_key()).encrypt(
        nonce,
        value.encode("utf-8"),
        context.encode("utf-8"),
    )
    return nonce + ciphertext


def decrypt_device_secret(ciphertext: bytes, *, context: str) -> str:
    if not isinstance(ciphertext, (bytes, bytearray)) or len(ciphertext) < 29:
        raise GatewayCredentialError("Stored Android credential is malformed")
    try:
        plaintext = AESGCM(_encryption_key()).decrypt(
            bytes(ciphertext[:12]),
            bytes(ciphertext[12:]),
            context.encode("utf-8"),
        )
        return plaintext.decode("utf-8")
    except Exception as exc:
        raise GatewayCredentialError("Stored Android credential cannot be decrypted") from exc


def fingerprint_device_identifier(value: str, *, context: str) -> str:
    """HMAC fingerprint for low-entropy identifiers such as SIM ICCIDs."""
    import hashlib
    import hmac

    if not isinstance(value, str) or not value or len(value) > 256:
        raise GatewayCredentialError("Device identifier is invalid")
    # Domain-separate the ICCID HMAC key from the AES-GCM encryption key.
    # This prevents cross-protocol key reuse when the same root secret is rotated.
    key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"android-gateway/iccid-fingerprint/v1",
    ).derive(_encryption_key())
    return hmac.new(
        key,
        context.encode("utf-8") + b"\x00" + value.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
