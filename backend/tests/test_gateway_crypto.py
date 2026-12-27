import base64
import secrets

import pytest
from pydantic import SecretStr

from app.config import settings
from app.gateway_crypto import (
    GatewayCredentialError,
    decrypt_device_secret,
    encrypt_device_secret,
    fingerprint_device_identifier,
)


def configure_test_key(monkeypatch):
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
    monkeypatch.setattr(settings, "android_gateway_credentials_encryption_key", SecretStr(key))


def test_device_secret_round_trip_uses_authenticated_encryption(monkeypatch):
    configure_test_key(monkeypatch)
    secret = "device-basic-auth-password"

    encrypted = encrypt_device_secret(
        secret,
        context="gateway:tenant-1:device-1:basic-auth",
    )

    assert secret.encode() not in encrypted
    assert decrypt_device_secret(
        encrypted,
        context="gateway:tenant-1:device-1:basic-auth",
    ) == secret


def test_device_secret_cannot_be_decrypted_with_another_context(monkeypatch):
    configure_test_key(monkeypatch)
    encrypted = encrypt_device_secret(
        "signing-key",
        context="gateway:tenant-1:device-1:webhook-hmac",
    )

    with pytest.raises(GatewayCredentialError):
        decrypt_device_secret(
            encrypted,
            context="gateway:tenant-2:device-1:webhook-hmac",
        )


def test_device_secret_tampering_is_rejected(monkeypatch):
    configure_test_key(monkeypatch)
    encrypted = bytearray(
        encrypt_device_secret(
            "another-secret",
            context="gateway:tenant:device:basic-auth",
        )
    )
    encrypted[-1] ^= 0x01

    with pytest.raises(GatewayCredentialError):
        decrypt_device_secret(
            bytes(encrypted),
            context="gateway:tenant:device:basic-auth",
        )


def test_invalid_or_missing_encryption_key_fails_closed(monkeypatch):
    monkeypatch.setattr(settings, "android_gateway_credentials_encryption_key", SecretStr(""))
    with pytest.raises(GatewayCredentialError, match="required"):
        encrypt_device_secret(
            "secret",
            context="gateway:tenant:device",
        )

    monkeypatch.setattr(settings, "android_gateway_credentials_encryption_key", SecretStr("not-base64"))
    with pytest.raises(GatewayCredentialError):
        encrypt_device_secret(
            "secret",
            context="gateway:tenant:device",
        )


def test_iccid_fingerprint_is_stable_but_context_and_value_separated(monkeypatch):
    configure_test_key(monkeypatch)
    first = fingerprint_device_identifier(
        "8948000000000000001",
        context="gateway:tenant:device:sim:1:iccid",
    )
    assert first == fingerprint_device_identifier(
        "8948000000000000001",
        context="gateway:tenant:device:sim:1:iccid",
    )
    assert first != fingerprint_device_identifier(
        "8948000000000000002",
        context="gateway:tenant:device:sim:1:iccid",
    )
    assert first != fingerprint_device_identifier(
        "8948000000000000001",
        context="gateway:tenant:device:sim:2:iccid",
    )
    assert len(first) == 64
