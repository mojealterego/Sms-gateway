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


class _FakeResult:
    def __init__(self, *, scalar=None, row=None):
        self._scalar = scalar
        self._row = row

    def mappings(self):
        return self

    def first(self):
        return self._row

    def scalar_one_or_none(self):
        return self._scalar


class _FakeSession:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    def begin(self):
        return self

    async def execute(self, statement, params=None):
        self.calls.append((str(statement), params or {}))
        if not self.results:
            raise AssertionError("Unexpected database call")
        return self.results.pop(0)


DEVICE_ID = "00000000-0000-4000-8000-000000000001"
TENANT_ID = "00000000-0000-4000-8000-000000000002"


@pytest.mark.asyncio
async def test_claim_event_returns_attempt_token_for_new_event(monkeypatch):
    session = _FakeSession([
        _FakeResult(row={"tenant_id": TENANT_ID, "status": "ONLINE"}),
        _FakeResult(scalar=1),
    ])
    monkeypatch.setattr("app.android_webhook_receiver.SessionLocal", lambda: session)

    claim = await AndroidWebhookReceiver()._claim_event(
        device_id=DEVICE_ID,
        provider_event_id="evt-new",
        event_type="sms:received",
    )

    assert claim == (TENANT_ID, 1)
    insert_sql, insert_params = session.calls[1]
    assert "RETURNING attempts" in insert_sql
    assert insert_params["event_id"] == "evt-new"


@pytest.mark.asyncio
async def test_claim_event_increments_attempt_token_after_expired_lease(monkeypatch):
    session = _FakeSession([
        _FakeResult(row={"tenant_id": TENANT_ID, "status": "ONLINE"}),
        _FakeResult(scalar=None),
        _FakeResult(row={
            "id": 42,
            "processing_status": "PROCESSING",
            "received_at": None,
            "processing_started_at": None,
            "attempts": 1,
        }),
        _FakeResult(scalar=2),
    ])
    monkeypatch.setattr("app.android_webhook_receiver.SessionLocal", lambda: session)

    claim = await AndroidWebhookReceiver()._claim_event(
        device_id=DEVICE_ID,
        provider_event_id="evt-retry",
        event_type="sms:delivered",
    )

    assert claim == (TENANT_ID, 2)
    update_sql, update_params = session.calls[3]
    assert "attempts=attempts+1" in update_sql
    assert "RETURNING attempts" in update_sql
    assert update_params == {"id": 42}


@pytest.mark.asyncio
async def test_stale_webhook_worker_cannot_finish_a_newer_attempt(monkeypatch):
    session = _FakeSession([_FakeResult(scalar=None)])
    monkeypatch.setattr("app.android_webhook_receiver.SessionLocal", lambda: session)

    finished = await AndroidWebhookReceiver()._finish_event(
        device_id=DEVICE_ID,
        provider_event_id="evt-race",
        attempt=1,
        success=False,
        error_code="ANDROID_WEBHOOK_PROCESSING_ERROR",
    )

    assert finished is False
    update_sql, params = session.calls[0]
    assert "AND attempts=:attempt" in update_sql
    assert "AND processing_status='PROCESSING'" in update_sql
    assert "RETURNING id" in update_sql
    assert params["attempt"] == 1
    assert params["device"] == DEVICE_ID
    assert params["event_id"] == "evt-race"


@pytest.mark.asyncio
async def test_current_webhook_worker_can_finish_its_own_attempt(monkeypatch):
    session = _FakeSession([_FakeResult(scalar=99)])
    monkeypatch.setattr("app.android_webhook_receiver.SessionLocal", lambda: session)

    finished = await AndroidWebhookReceiver()._finish_event(
        device_id=DEVICE_ID,
        provider_event_id="evt-current",
        attempt=3,
        success=True,
        error_code=None,
    )

    assert finished is True
    assert session.calls[0][1]["attempt"] == 3


class _FencedEventSession:
    def __init__(self, *, current_attempt: int):
        self.current_attempt = current_attempt
        self.status = "PROCESSING"
        self.last_error_code = None
        self.processed_at = None
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    def begin(self):
        return self

    async def execute(self, statement, params=None):
        sql = str(statement)
        values = params or {}
        self.calls.append((sql, values))
        if "UPDATE gateway_webhook_events" not in sql:
            raise AssertionError("Unexpected SQL in fenced event test")
        if (
            values["attempt"] != self.current_attempt
            or self.status != "PROCESSING"
        ):
            return _FakeResult(scalar=None)

        self.status = values["status"]
        self.last_error_code = values["error"]
        if values["success"]:
            self.processed_at = "now"
        return _FakeResult(scalar=101)


@pytest.mark.asyncio
async def test_expired_worker_cannot_overwrite_reclaimed_event(monkeypatch):
    session = _FencedEventSession(current_attempt=2)
    monkeypatch.setattr("app.android_webhook_receiver.SessionLocal", lambda: session)
    receiver = AndroidWebhookReceiver()

    stale_finished = await receiver._finish_event(
        device_id=DEVICE_ID,
        provider_event_id="evt-fenced",
        attempt=1,
        success=False,
        error_code="ANDROID_WEBHOOK_PROCESSING_ERROR",
    )

    assert stale_finished is False
    assert session.status == "PROCESSING"
    assert session.last_error_code is None

    current_finished = await receiver._finish_event(
        device_id=DEVICE_ID,
        provider_event_id="evt-fenced",
        attempt=2,
        success=True,
        error_code=None,
    )

    assert current_finished is True
    assert session.status == "PROCESSED"
    assert session.last_error_code is None
    assert session.processed_at == "now"

    stale_retry_finished = await receiver._finish_event(
        device_id=DEVICE_ID,
        provider_event_id="evt-fenced",
        attempt=1,
        success=False,
        error_code="late-stale-failure",
    )

    assert stale_retry_finished is False
    assert session.status == "PROCESSED"
    assert session.last_error_code is None


@pytest.mark.asyncio
@pytest.mark.parametrize("attempt", [0, -1, True, 1.5])
async def test_finish_event_rejects_invalid_attempt_token(monkeypatch, attempt):
    with pytest.raises(ValueError, match="positive integer"):
        await AndroidWebhookReceiver()._finish_event(
            device_id=DEVICE_ID,
            provider_event_id="evt-invalid-attempt",
            attempt=attempt,
            success=True,
            error_code=None,
        )
