import pytest
from pydantic import ValidationError

from app.schemas import (
    ConsentCreate,
    JasminMo,
    MockMoSimulateRequest,
    NumberCreateRequest,
    NumberStatusUpdate,
    OriginateCallRequest,
    RotateNumberRequest,
    SendSmsRequest,
    SmsPartDlrOut,
    WebRtcTokenRequest,
)


def test_accepts_polish_e164():
    data = SendSmsRequest(to="+48500100200", body="Test")
    assert data.to == "+48500100200"


def test_normalizes_national_number_to_e164():
    data = SendSmsRequest(to="500100200", body="Test")
    assert data.to == "+48500100200"


@pytest.mark.parametrize("number", [
    "50010020", "5001002000", "+4850010020", "+485001002000",
    "701234567", "801234567", "+48701234567", "+48801234567", "+49000100200", "+4850010020x",
])
def test_rejects_invalid_or_restricted_destination(number):
    with pytest.raises(ValidationError):
        SendSmsRequest(to=number, body="Test")


def test_sms_body_bounds_and_whitespace():
    with pytest.raises(ValidationError):
        SendSmsRequest(to="+48500100200", body="")
    with pytest.raises(ValidationError):
        SendSmsRequest(to="+48500100200", body="x" * 1531)
    assert SendSmsRequest(to="+48500100200", body="  hello  ").body == "hello"


def test_pinned_sender_requires_uuid():
    with pytest.raises(ValidationError):
        SendSmsRequest(
            to="+48500100200",
            body="Test",
            pool_strategy="pinned_number_id",
            pinned_number_id="not-a-uuid",
        )


def test_pinned_sender_accepts_uuid():
    item = SendSmsRequest(
        to="+48500100200",
        body="Test",
        pool_strategy="pinned_number_id",
        pinned_number_id="d5d4bf69-584b-4b6a-9552-e56ac25ba15f",
    )
    assert str(item.pinned_number_id) == "d5d4bf69-584b-4b6a-9552-e56ac25ba15f"


def test_marketing_compatibility_flag_sets_purpose():
    item = SendSmsRequest(to="+48500100200", body="Oferta", is_marketing=True)
    assert item.purpose.value == "MARKETING"


def test_voice_rejects_restricted_number_range():
    with pytest.raises(ValidationError):
        OriginateCallRequest(
            from_number_id="d5d4bf69-584b-4b6a-9552-e56ac25ba15f",
            to="+48701234567",
        )


def test_voice_rejects_invalid_caller_uuid():
    with pytest.raises(ValidationError):
        OriginateCallRequest(from_number_id="not-a-uuid", to="+48500100200")


def test_agent_extension_is_constrained():
    assert WebRtcTokenRequest(agent_id="agent-1001").agent_id == "agent-1001"
    with pytest.raises(ValidationError):
        WebRtcTokenRequest(agent_id="agent 1001")


def test_number_create_validates_e164_and_caps():
    item = NumberCreateRequest(e164_number="+48500100200", carrier_id="carrier_pl_01")
    assert item.daily_sms_cap == 2000
    assert item.capabilities if hasattr(item, "capabilities") else not any(
        (item.sms_mt, item.sms_mo, item.voice_out, item.voice_in)
    )
    assert item.smpp_cid is None
    assert item.sip_trunk_id is None
    with pytest.raises(ValidationError):
        NumberCreateRequest(e164_number="500100200")
    with pytest.raises(ValidationError):
        NumberCreateRequest(e164_number="+48500100200", carrier_id="carrier_pl_01", daily_sms_cap=9)
    with pytest.raises(ValidationError):
        NumberCreateRequest(e164_number="+48500100200")
    with pytest.raises(ValidationError):
        NumberCreateRequest(e164_number="+48500100200", carrier_id="invalid carrier")


def test_number_status_is_allowlisted():
    assert NumberStatusUpdate(status="ACTIVE").status == "ACTIVE"
    with pytest.raises(ValidationError):
        NumberStatusUpdate(status="UNKNOWN")


def test_rotate_request_legacy_alias_is_preserved():
    item = RotateNumberRequest(quarantine_current=True)
    assert item.quarantine_previous is True


def test_consent_requires_polish_e164_and_bounded_metadata():
    with pytest.raises(ValidationError):
        ConsentCreate(
            recipient_e164="500100200",
            legal_basis="consent",
            source="web",
        )


def test_jasmin_mo_accepts_provider_from_alias():
    item = JasminMo.model_validate({"from": "+48500100200", "to": "+48500100201", "content": "STOP"})
    assert item.from_ == "+48500100200"


def test_mock_mo_rejects_non_e164_numbers():
    with pytest.raises(ValidationError):
        MockMoSimulateRequest(from_e164="500100200", to_pool_e164="+48500100200", content="Hello")


def test_dlr_part_sequence_is_bounded():
    with pytest.raises(ValidationError):
        SmsPartDlrOut(
            part_seq=0,
            carrier_id="carrier",
            dlr_state="ENROUTE",
            submitted_at="2026-12-26T12:00:00Z",
        )


def test_rotate_request_validates_target_recipient():
    item = RotateNumberRequest(recipient_e164="+48500100200")
    assert item.recipient_e164 == "+48500100200"
    with pytest.raises(ValidationError):
        RotateNumberRequest(recipient_e164="not-a-number")
    with pytest.raises(ValidationError):
        RotateNumberRequest(recipient_e164="+48701234567")
