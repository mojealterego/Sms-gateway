import pytest

from app.source_integrations import (
    SourceIntegrationError,
    SourcePolicy,
    source_integration_registry,
)


def test_all_supplied_artifacts_have_explicit_roles():
    sources = source_integration_registry.all()
    assert len(sources) == 15
    assert {source.policy for source in sources} == {
        SourcePolicy.TEST_ONLY,
        SourcePolicy.EXTERNAL_PROVIDER,
        SourcePolicy.FRONTEND_ONLY,
        SourcePolicy.TOOLING_ONLY,
    }


def test_twilio_skill_is_test_only_not_production_provider():
    with pytest.raises(SourceIntegrationError, match="test_mode=true"):
        source_integration_registry.assert_runtime_allowed("twilio_local_emulator")

    assert source_integration_registry.assert_runtime_allowed(
        "twilio_local_emulator",
        test_mode=True,
    ).key == "TWILIO_LOCAL_EMULATOR"


@pytest.mark.parametrize(
    "key",
    ["ONLINE_SIM_BOT", "SMS_MAN_VIRTUAL_NUMBERS", "ION_PHONE_INPUT", "DCACHE", "LITHO", "NEWPIPE", "OPENR", "OPEN_IOV", "ASTRYX"],
)
def test_non_runtime_sources_fail_closed(key):
    with pytest.raises(SourceIntegrationError, match="not a production SMS runtime"):
        source_integration_registry.assert_runtime_allowed(key)
