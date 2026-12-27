import pytest
from pydantic import ValidationError

from app.schemas import GatewayDeviceCreateRequest, GatewayCostCreateRequest, NumberCreateRequest


def test_android_number_requires_sim_id_for_sms_capabilities():
    with pytest.raises(ValidationError, match="gateway_sim_id is required"):
        NumberCreateRequest(
            e164_number="+48500100200",
            carrier_id="android-sim",
            sms_transport="ANDROID",
            sms_mt=True,
        )


def test_android_number_accepts_sim_binding_without_smpp_connector():
    value = NumberCreateRequest(
        e164_number="+48500100200",
        carrier_id="android-sim",
        sms_transport="ANDROID",
        gateway_sim_id="00000000-0000-4000-8000-000000000001",
        sms_mt=True,
        sms_mo=True,
    )
    assert value.sms_transport == "ANDROID"
    assert value.gateway_sim_id is not None
    assert value.smpp_cid is None


def test_smpp_number_requires_smpp_connector_for_sms():
    with pytest.raises(ValidationError, match="SMPP connector"):
        NumberCreateRequest(
            e164_number="+48500100200",
            carrier_id="carrier",
            sms_mt=True,
        )


def test_smpp_number_rejects_android_sim_binding():
    with pytest.raises(ValidationError, match="available only for ANDROID"):
        NumberCreateRequest(
            e164_number="+48500100200",
            carrier_id="carrier",
            smpp_cid="smpp-main",
            gateway_sim_id="00000000-0000-4000-8000-000000000001",
        )


def test_private_android_device_requires_provider_device_id():
    with pytest.raises(ValidationError, match="provider_device_id is required"):
        GatewayDeviceCreateRequest(
            display_name="Private device",
            api_mode="PRIVATE",
            api_base_url="https://gateway.example.test/api/3rdparty/v1",
            auth_username="api-user",
            auth_password="long-private-password",
            webhook_signing_key="S" * 40,
        )


def test_cost_ledger_amount_is_micropln_integer():
    with pytest.raises(ValidationError):
        GatewayCostCreateRequest(
            entry_type="SIM_SUBSCRIPTION",
            direction="COST",
            amount_micropln=-1,
            external_reference="subscription-2026-12",
        )
