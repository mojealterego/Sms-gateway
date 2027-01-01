import pytest

from runtime.omega_x_engine import EngineConfig, EngineInputError, OmegaXEngine
from runtime.omega_x_engine.self_audit import AuditAction, OwnedAsset, SelfAuditBoundaryError


def test_full_l0_to_l4_pipeline_is_executable():
    engine = OmegaXEngine(EngineConfig(owner_assets=(OwnedAsset("sms-gateway", "service"),)))
    cycle = engine.process([
        {"source": "sdr", "event_type": "rf_activity", "device_id": "sdr-1", "frequency_hz": 433920000},
        {"event_type": "navigation", "latitude": 50.2649, "longitude": 19.0238, "accuracy_m": 5},
        {"transport": "USB", "class_before": "HID", "class_after": "MASS_STORAGE", "device_id": "usb-1"},
    ])
    assert cycle.accepted_events == 3
    assert [layer.layer.value for layer in cycle.layers] == ["L0_HAL_INGEST", "L1_PHY_CORE", "L2_GEO_CORE", "L3_GRAPH_SEC", "L4_APEX_SELF_AUDIT"]
    assert cycle.layers[-1].evidence[0]["plans"][0]["asset_id"] == "sms-gateway"
    assert cycle.defensive_only is True


def test_engine_rejects_sensitive_event_without_stopping_safe_batch():
    engine = OmegaXEngine()
    cycle = engine.process([{"password": "never"}, {"source": "sdr", "event_type": "rf_activity"}])
    assert cycle.accepted_events == 1
    assert cycle.rejected_events == 1


def test_engine_rejects_active_mutation_configuration():
    with pytest.raises(ValueError):
        OmegaXEngine(EngineConfig(allow_active_network_mutation=True))


def test_self_audit_is_owner_scoped():
    engine = OmegaXEngine(EngineConfig(owner_assets=(OwnedAsset("owned-1", "digital-twin"),)))
    assert engine.audit.plan("owned-1", action=AuditAction.VALIDATE_CONFIGURATION)["external_targeting"] is False
    with pytest.raises(SelfAuditBoundaryError):
        engine.audit.plan("external-host")


def test_batch_limit_is_enforced():
    with pytest.raises(EngineInputError):
        OmegaXEngine(EngineConfig(max_events_per_cycle=1)).process([{}, {}])
