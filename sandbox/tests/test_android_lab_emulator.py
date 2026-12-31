import json

import pytest

from sandbox.emulators.android_lab_emulator import (
    AndroidLabEmulator,
    LabEvent,
    LabFailure,
)


def make_emulator(failure=LabFailure.NONE):
    return AndroidLabEmulator(
        device_id="lab-device-01",
        webhook_secret=b"lab-secret-012345678901234567890123",
        clock=lambda: 1_700_000_000,
        failure=failure,
    )


def send(emulator):
    return emulator.send_sms(
        message_id="00000000-0000-4000-8000-000000000001",
        recipient_e164="+48500100200",
        body="hello",
        sim_number=2,
    )


def test_multisim_submission_is_deterministic_and_idempotent():
    emulator = make_emulator()
    first = send(emulator)
    second = send(emulator)

    assert first == second
    assert first.provider_message_id == "LAB-00000000-0000-4000-8000-000000000001"


def test_signed_webhook_is_replayable_and_contains_provider_contract():
    emulator = make_emulator()
    message = send(emulator)
    callback = emulator.emit(message.message_id, LabEvent.SENT)

    assert callback.headers["X-Timestamp"] == "1700000000"
    assert callback.signature
    assert json.loads(callback.body) == {
        "deviceId": "lab-device-01",
        "event": "sms:sent",
        "id": message.message_id,
        "messageId": message.provider_message_id,
        "simNumber": 2,
    }
    assert emulator.replay(callback.event_id) == callback


def test_duplicate_and_out_of_order_events_are_preserved_for_receiver_tests():
    emulator = make_emulator()
    message = send(emulator)

    delivered = emulator.emit(message.message_id, LabEvent.DELIVERED)
    sent = emulator.emit(message.message_id, LabEvent.SENT)
    duplicate = emulator.emit(message.message_id, LabEvent.SENT)

    assert [event.event for event in emulator.events()] == [
        LabEvent.DELIVERED,
        LabEvent.SENT,
        LabEvent.SENT,
    ]
    assert len({delivered.event_id, sent.event_id, duplicate.event_id}) == 3


@pytest.mark.parametrize(
    ("failure", "exception"),
    [
        (LabFailure.REJECT_4XX, RuntimeError),
        (LabFailure.SERVER_5XX, RuntimeError),
        (LabFailure.TIMEOUT_BEFORE_ACCEPT, TimeoutError),
        (LabFailure.TIMEOUT_AFTER_ACCEPT, TimeoutError),
    ],
)
def test_fault_modes_are_explicit(failure, exception):
    emulator = make_emulator(failure)
    with pytest.raises(exception):
        send(emulator)

    if failure is LabFailure.TIMEOUT_AFTER_ACCEPT:
        assert len(emulator.events()) == 0
        assert emulator._messages


def test_received_event_supports_mobile_originated_sms_fixture():
    emulator = make_emulator()
    message = send(emulator)
    callback = emulator.emit(message.message_id, LabEvent.RECEIVED, reason="lab-mo")
    assert json.loads(callback.body)["event"] == "sms:received"
