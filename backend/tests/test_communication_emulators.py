from app.communication_emulators import CommunicationEmulator, EmulatorError


def test_catalog_only_profiles_have_userspace_emulator():
    emulator = CommunicationEmulator()
    assert "bluetooth" in emulator.profiles()
    assert "optical" in emulator.profiles()
    assert "sms-smpp" not in emulator.profiles()


def test_emulator_emits_signed_envelope_and_verifies_it():
    emulator = CommunicationEmulator()
    event = emulator.emit(
        profile="bluetooth",
        payload_kind="metadata",
        payload={"device_id": "virtual-device-1", "rssi": -42},
    )
    assert event["mode"] == "simulator"
    assert event["hardware_access"] is False
    assert emulator.verify(event) is True
    event["payload"]["rssi"] = -99
    assert emulator.verify(event) is False


def test_active_transport_cannot_be_routed_to_emulator():
    emulator = CommunicationEmulator()
    try:
        emulator.emit(profile="sms-smpp", payload_kind="sms", payload={"text": "test"})
    except EmulatorError as exc:
        assert "production driver" in str(exc)
    else:
        raise AssertionError("active SMS transport must not be silently simulated")
