import pytest

from runtime.omega_x_engine import OmegaXAddonSuite, OmegaXEngine
from runtime.omega_x_engine.addons import AddonError


def test_addon_suite_covers_zero_copy_phy_geo_graph_overlay_pqc_and_bts():
    suite = OmegaXAddonSuite.create(ring_capacity=2)
    suite.ring.publish({"event_id": "1"})
    suite.ring.publish({"event_id": "2"})
    suite.ring.publish({"event_id": "3"})
    assert suite.ring.dropped == 1
    assert suite.phy.extract({"source": "sdr", "event_type": "rf_activity", "metadata": {"modulation": "OOK"}})["classification"] == "passive-rf-observation"
    assert suite.hidden_traffic.classify({"protocol": "tor"})["content_inspection"] is False
    assert suite.pqc.describe()["native_provider_loaded"] is False
    assert suite.bts.plan(owner_asset_id="owned-1", scenario="suCI-rotation")["radio_transmission"] is False


def test_engine_uses_addons_in_all_relevant_layers():
    result = OmegaXEngine().process([
        {"source": "sdr", "event_type": "rf_activity", "device_id": "sdr-1", "protocol": "tor", "metadata": {"modulation": "OOK", "snr_db": 3}},
        {"latitude": 50.2, "longitude": 19.0},
    ])
    assert result.layers[0].evidence[-1]["raw_payloads"] is False
    assert result.layers[1].evidence[0]["modulation"] == "OOK"
    assert result.layers[2].evidence[0]["fusion"] == "robust-median"
    assert result.layers[3].evidence[0]["overlay_metadata"][0]["content_inspection"] is False
    assert result.layers[4].evidence[0]["addons"]["pqc"]["mode"] == "catalog-only"


def test_bts_addon_rejects_unscoped_identifier():
    with pytest.raises(AddonError):
        OmegaXAddonSuite.create().bts.plan(owner_asset_id="../external", scenario="test")
