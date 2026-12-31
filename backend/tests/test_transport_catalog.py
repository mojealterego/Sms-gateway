import pytest

from app.transport_catalog import (
    TransportConfigurationError,
    TransportKey,
    TransportPolicy,
    normalize_sms_transport,
    transport_catalog,
)


def test_catalog_contains_all_integrated_source_roles():
    profiles = {profile.key: profile for profile in transport_catalog.all()}

    assert set(profiles) == {
        TransportKey.ANDROID,
        TransportKey.JASMIN,
        TransportKey.LTE_5G_LAB,
        TransportKey.SKYPE_COMPATIBILITY,
    }
    assert profiles[TransportKey.ANDROID].capabilities.mo is True
    assert profiles[TransportKey.LTE_5G_LAB].policy is TransportPolicy.LAB_ONLY
    assert profiles[TransportKey.SKYPE_COMPATIBILITY].policy is TransportPolicy.REFERENCE_ONLY


@pytest.mark.parametrize("value", ["android", "ANDROID", "jasmin"])
def test_normalize_sms_transport_is_case_insensitive(value):
    expected = TransportKey.ANDROID if value.lower() == "android" else TransportKey.JASMIN
    assert normalize_sms_transport(value) is expected


def test_empty_transport_preserves_existing_jasmin_default():
    assert normalize_sms_transport(None) is TransportKey.JASMIN
    assert normalize_sms_transport("  ") is TransportKey.JASMIN


def test_unknown_transport_fails_closed():
    with pytest.raises(TransportConfigurationError, match="Unknown SMS transport"):
        normalize_sms_transport("twilio-without-an-adapter")


def test_reference_only_skype_cannot_submit_sms():
    with pytest.raises(TransportConfigurationError, match="reference-only"):
        transport_catalog.assert_sms_allowed(TransportKey.SKYPE_COMPATIBILITY)


def test_lte_5g_requires_explicit_lab_mode():
    with pytest.raises(TransportConfigurationError, match="lab_mode=true"):
        transport_catalog.assert_sms_allowed(TransportKey.LTE_5G_LAB)

    assert (
        transport_catalog.assert_sms_allowed(
            TransportKey.LTE_5G_LAB,
            lab_mode=True,
        ).key
        is TransportKey.LTE_5G_LAB
    )


def test_production_sms_catalog_contains_only_real_runtime_transports():
    assert {
        profile.key for profile in transport_catalog.production_sms()
    } == {TransportKey.ANDROID, TransportKey.JASMIN}
