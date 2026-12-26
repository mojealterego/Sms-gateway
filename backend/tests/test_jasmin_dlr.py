from urllib.parse import urlencode

import pytest

from app.jasmin_dlr import JasminDlrError, parse_native_dlr

TOKEN = "test-native-jasmin-dlr-token-0123456789"


def test_parse_level_one_native_callback_without_smsc_id():
    body = urlencode({"id": "jasmin-123", "message_status": "ESME_ROK",
                      "level": "1", "connector": "pl_primary_smpp"}).encode()
    result = parse_native_dlr(body, TOKEN, TOKEN)
    assert result.jasmin_id == "jasmin-123"
    assert result.level == 1
    assert result.smsc_id is None


def test_parse_level_two_native_callback_with_smsc_id():
    body = urlencode({"id": "jasmin-123", "id_smsc": "smsc-987",
                      "message_status": "DELIVRD", "level": "2",
                      "connector": "pl_primary_smpp", "err": "000"}).encode()
    result = parse_native_dlr(body, TOKEN, TOKEN)
    assert result.smsc_id == "smsc-987"
    assert result.status == "DELIVRD"


@pytest.mark.parametrize("body", [
    b"id=x&id=y&message_status=DELIVRD&level=2&connector=pl",
    b"id=x&message_status=DELIVRD&level=4&connector=pl",
    b"id=x&message_status=DELIVRD&level=2",
    b"id=x&message_status=DELIVRD&level=2&connector=pl&err=%0A",
])
def test_reject_malformed_or_ambiguous_callback(body):
    with pytest.raises(JasminDlrError):
        parse_native_dlr(body, TOKEN, TOKEN)


def test_reject_wrong_token_and_oversized_body():
    body = b"id=x&message_status=DELIVRD&level=2&connector=pl"
    with pytest.raises(JasminDlrError):
        parse_native_dlr(body, "wrong", TOKEN)
    with pytest.raises(JasminDlrError):
        parse_native_dlr(b"x" * 16385, TOKEN, TOKEN)
