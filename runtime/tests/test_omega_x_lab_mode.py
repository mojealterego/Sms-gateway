import pytest

from runtime.omega_x_engine import LabModeConfig, LabModeError, LabScenario, PurpleTeamLab


def test_purple_team_lab_uses_synthetic_canary_and_twin_only_injection():
    lab = PurpleTeamLab(LabModeConfig(enabled=True, owner_asset_ids=("sms-gateway",)))
    canary = lab.issue_canary(asset_id="sms-gateway")
    assert canary["synthetic"] is True
    assert canary["real_credentials"] is False
    plan = lab.plan_injection(asset_id="sms-gateway", scenario=LabScenario.CANARY_EXFILTRATION, fixture_id=canary["fixture_id"])
    result = lab.execute_simulated(plan)
    assert result["executed"] is True
    assert result["simulated"] is True
    assert result["real_network_transmission"] is False


def test_synthetic_input_fixture_never_reads_real_keyboard():
    lab = PurpleTeamLab(LabModeConfig(enabled=True, owner_asset_ids=("twin-1",)))
    fixture = lab.create_input_fixture(asset_id="twin-1", sequence="TEST_ONLY")
    assert fixture["captured_from_real_keyboard"] is False
    assert fixture["synthetic"] is True


def test_external_asset_is_rejected():
    lab = PurpleTeamLab(LabModeConfig(enabled=True, owner_asset_ids=("owned-1",)))
    with pytest.raises(LabModeError):
        lab.issue_canary(asset_id="external-1")


def test_lab_must_be_explicitly_enabled():
    with pytest.raises(LabModeError):
        PurpleTeamLab(LabModeConfig(enabled=False, owner_asset_ids=("owned-1",)))
