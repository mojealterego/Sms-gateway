import pytest
from pydantic import ValidationError
from app.schemas import SendSmsRequest,VoiceCallRequest

def test_accepts_polish_e164():
    data=SendSmsRequest(to="+48500100200",body="Test")
    assert data.to=="+48500100200"

@pytest.mark.parametrize("number",[
    "500100200","+4850010020","+485001002000","+48701234567","+48801234567","+49000100200"
])
def test_rejects_invalid_or_premium_destination(number):
    with pytest.raises(ValidationError):
        SendSmsRequest(to=number,body="Test")

def test_pinned_sender_requires_uuid():
    with pytest.raises(ValidationError):
        SendSmsRequest(to="+48500100200",body="Test",pool_strategy="pinned_number_id",pinned_number_id="not-a-uuid")

def test_voice_rejects_unqualified_number_range():
    with pytest.raises(ValidationError):
        VoiceCallRequest(from_number_id="d5d4bf69-584b-4b6a-9552-e56ac25ba15f",to="+48701234567")


def test_voice_caller_number_id_must_be_uuid():
    with pytest.raises(ValidationError):
        VoiceCallRequest(from_number_id="not-a-uuid",to="+48500100200")
