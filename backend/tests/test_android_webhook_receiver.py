import hashlib
import hmac

import pytest

from app.android_webhook_receiver import (
    AndroidWebhookError,
    AndroidWebhookReceiver,
)
from app.config import settings


def sign(secret: str, raw_body: bytes, timestamp: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        raw_body + timestamp.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def test_android_webhook_signature_accepts_valid_raw_body_and_timestamp(monkeypatch):
    monkeypatch.setattr(settings, "android_gateway_webhook_max_age_seconds", 300)
    body = b'{"id":"evt_123","event":"sms:received"}'
    timestamp = "1800000000"
    receiver = AndroidWebhookReceiver()

    receiver.verify_signature(
        signing_key="K" * 40,
        raw_body=body,
        signature=sign("K" * 40, body, timestamp),
        timestamp=timestamp,
        now=1_800_000_000,
    )


def test_android_webhook_signature_is_bound_to_exact_body(monkeypatch):
    monkeypatch.setattr(settings, "android_gateway_webhook_max_age_seconds", 300)
    body = b'{"event":"sms:received"}'
    timestamp = "1800000000"
    receiver = AndroidWebhookReceiver()

    with pytest.raises(AndroidWebhookError) as error:
        receiver.verify_signature(
            signing_key="K" * 40,
            raw_body=body + b" ",
            signature=sign("K" * 40, body, timestamp),
            timestamp=timestamp,
            now=1_800_000_000,
        )
    assert error.value.error_code == "ANDROID_WEBHOOK_SIGNATURE"


def test_android_webhook_rejects_replayed_or_stale_timestamp(monkeypatch):
    monkeypatch.setattr(settings, "android_gateway_webhook_max_age_seconds", 300)
    body = b'{"id":"evt_123"}'
    timestamp = "1800000000"
    with pytest.raises(AndroidWebhookError) as error:
        AndroidWebhookReceiver().verify_signature(
            signing_key="K" * 40,
            raw_body=body,
            signature=sign("K" * 40, body, timestamp),
            timestamp=timestamp,
            now=1_800_000_301,
        )
    assert error.value.error_code == "ANDROID_WEBHOOK_STALE"


@pytest.mark.parametrize("timestamp", ["", "-1", "now", "1.5", "１２３"])
def test_android_webhook_rejects_invalid_timestamp(timestamp):
    with pytest.raises(AndroidWebhookError):
        AndroidWebhookReceiver().verify_signature(
            signing_key="K" * 40,
            raw_body=b"{}",
            signature="0" * 64,
            timestamp=timestamp,
            now=1_800_000_000,
        )


def test_android_webhook_rejects_invalid_signature_format():
    with pytest.raises(AndroidWebhookError) as error:
        AndroidWebhookReceiver().verify_signature(
            signing_key="K" * 40,
            raw_body=b"{}",
            signature="sha256=" + "0" * 64,
            timestamp="1800000000",
            now=1_800_000_000,
        )
    assert error.value.error_code == "ANDROID_WEBHOOK_SIGNATURE"


def test_android_webhook_rejects_oversized_body():
    with pytest.raises(AndroidWebhookError) as error:
        AndroidWebhookReceiver().verify_signature(
            signing_key="K" * 40,
            raw_body=b"x" * (256 * 1024 + 1),
            signature="0" * 64,
            timestamp="1800000000",
            now=1_800_000_000,
        )
    assert error.value.http_status == 413
