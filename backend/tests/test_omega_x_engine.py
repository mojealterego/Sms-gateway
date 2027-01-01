import pytest

from app.omega_x_engine import (
    OmegaXInputError,
    correlate_observations,
    evidence_id,
    list_capabilities,
    sanitize_observation,
)


def test_pdf_domains_are_explicitly_capability_gated():
    rows = {row["key"]: row for row in list_capabilities()}
    assert rows["waveform-acquisition"]["mode"] == "driver-required"
    assert rows["ebpf-xdp-af-xdp"]["mode"] == "privileged-host-required"
    assert rows["network-graph-defence"]["mode"] == "active"
    assert rows["active-radio-or-packet-injection"]["mode"] == "catalog-only"


def test_metadata_is_normalized_and_evidence_hash_is_deterministic():
    observation = {"device_id": "dev-1", "event_type": "rf_activity", "frequency_hz": 2400000000}
    clean = sanitize_observation(observation)
    assert clean == observation
    assert evidence_id(clean) == evidence_id(dict(reversed(list(clean.items()))))


@pytest.mark.parametrize("field", ["password", "keylogging", "raw_iq", "inject_packet", "shell_command"])
def test_sensitive_capture_and_active_control_are_rejected(field):
    with pytest.raises(OmegaXInputError):
        sanitize_observation({field: "blocked"})


def test_defensive_correlation_is_alert_only():
    result = correlate_observations([
        {"transport": "USB", "class_before": "HID", "class_after": "MASS_STORAGE"},
        {"event_type": "rf_activity", "correlation_tag": "device-1", "frequency_hz": 433920000},
        {"xdp_available": False, "net_admin": False},
    ])
    assert result["defensive_only"] is True
    assert result["mode"] == "passive-alert-only"
    assert {row["key"] for row in result["findings"]} == {
        "suspicious_usb_reclassification", "rf_activity_requires_review", "kernel_fast_path_unavailable"
    }
    assert all(row["action"] != "INJECT" for row in result["findings"])
