import pytest

from app.mo_ingestion import InboundSmsValidationError, prepare_inbound_sms


def test_inbound_sms_preserves_text_and_detects_stop():
    result=prepare_inbound_sms(" STOP ")
    assert result["text"]=="STOP"
    assert result["opted_out"] is True
    assert result["encoding"]=="GSM7"
    assert result["parts_count"]==1


def test_inbound_sms_uses_real_gsm7_segmentation():
    result=prepare_inbound_sms("A"*161)
    assert result["encoding"]=="GSM7"
    assert result["parts_count"]==2
    assert result["data_coding"]==0


def test_inbound_sms_uses_ucs2_for_polish_characters():
    result=prepare_inbound_sms("Zażółć gęślą jaźń")
    assert result["encoding"]=="UCS2"
    assert result["data_coding"]==8
    assert result["parts_count"]==1


def test_inbound_sms_accepts_exact_ten_part_gsm7_boundary():
    result=prepare_inbound_sms("A"*1530)
    assert result["parts_count"]==10


@pytest.mark.parametrize("content", ["", "   ", "A"*1531, "ż"*674])
def test_inbound_sms_rejects_empty_oversized_or_more_than_ten_parts(content):
    with pytest.raises(InboundSmsValidationError):
        prepare_inbound_sms(content)


def test_inbound_sms_does_not_change_non_stop_text():
    result=prepare_inbound_sms("Proszę wpisać STOP na stronie")
    assert result["opted_out"] is False
