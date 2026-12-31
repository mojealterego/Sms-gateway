from app.communication_catalog import IntegrationMode, get_profile, list_profiles, validate_profile_request
from app.security_intelligence import classify_signals


def test_catalog_contains_active_sms_and_catalog_only_optical():
    profiles = list_profiles()
    by_key = {row["key"]: row for row in profiles}
    assert by_key["sms-smpp"]["mode"] == IntegrationMode.ACTIVE.value
    assert by_key["optical"]["mode"] == IntegrationMode.CATALOG_ONLY.value
    assert "IrDA" in by_key["optical"]["standards"]


def test_profile_validation_rejects_unprovisioned_hardware():
    try:
        validate_profile_request("bluetooth", payload_kind="metadata")
    except ValueError as exc:
        assert "catalog-only" in str(exc)
    else:
        raise AssertionError("catalog-only hardware must not be reported active")


def test_profile_validation_accepts_sms_intent():
    assert validate_profile_request("sms-smpp", payload_kind="sms")["accepted"] is True
    assert get_profile("SMS-SMPP")["key"] == "sms-smpp"


def test_defensive_classifier_returns_safe_response():
    matches = classify_signals(["bad_hmac", "stale_timestamp"])
    assert matches[0]["key"] == "replay_or_rogue_callback"
    assert matches[0]["defensive_only"] is True
