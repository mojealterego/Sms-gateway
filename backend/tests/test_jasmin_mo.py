from urllib.parse import urlencode

import pytest

from app.jasmin_mo import JasminMoError, parse_native_mo


TOKEN = "test-native-jasmin-mo-token-0123456789"


def test_parse_native_mo_form():
    body = urlencode({
        "from": "+48500100200",
        "to": "+48500100201",
        "content": "STOP",
        "coding": "0",
    }).encode()
    result = parse_native_mo(body, TOKEN, TOKEN)
    assert result.from_e164 == "+48500100200"
    assert result.to_e164 == "+48500100201"
    assert result.content == "STOP"


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"from=%2B48500100200&to=%2B48500100201",
        b"from=x&to=y&content=ok&content=duplicate",
        b"from=x&to=y&content=",
        b"from=x&to=y&content=" + b"A" * 1531,
        b"not-a-form",
    ],
)
def test_reject_invalid_or_ambiguous_mo_forms(body):
    with pytest.raises(JasminMoError):
        parse_native_mo(body, TOKEN, TOKEN)


def test_reject_wrong_token_and_oversized_body():
    body = urlencode({
        "from": "+48500100200",
        "to": "+48500100201",
        "content": "Hello",
    }).encode()
    with pytest.raises(JasminMoError):
        parse_native_mo(body, "wrong", TOKEN)
    with pytest.raises(JasminMoError):
        parse_native_mo(b"x" * 16385, TOKEN, TOKEN)


def test_reject_token_embedded_in_form_body():
    body = urlencode({
        "from": "+48500100200",
        "to": "+48500100201",
        "content": "Hello",
        "token": TOKEN,
    }).encode()
    with pytest.raises(JasminMoError, match="query string"):
        parse_native_mo(body, TOKEN, TOKEN)
