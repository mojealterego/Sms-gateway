import base64
import hashlib
import hmac
import time

import pytest

from app.config import reveal_secret, settings
from app.security import (
    SecurityError,
    check_geo_fencing,
    generate_ephemeral_sip_password,
    generate_turn_credentials,
    sign_webhook_payload,
    verify_api_key,
    verify_callback_signature,
)


def test_api_key_verification_handles_missing_and_wrong_values():
    assert verify_api_key(reveal_secret(settings.api_key))
    assert not verify_api_key(None)
    assert not verify_api_key("")
    assert not verify_api_key("wrong")


def test_callback_hmac_is_bound_to_exact_body():
    body = b'{"event":"sms.delivered"}'
    signature = hmac.new(
        reveal_secret(settings.internal_callback_secret).encode(),
        body,
        hashlib.sha256,
    ).hexdigest()
    assert verify_callback_signature(body, "sha256=" + signature)
    assert not verify_callback_signature(body + b" ", "sha256=" + signature)
    assert not verify_callback_signature(body, "sha256=short")


def test_webhook_signing_is_deterministic_and_order_independent():
    first = sign_webhook_payload({"b": 2, "a": 1})
    second = sign_webhook_payload({"a": 1, "b": 2})
    assert first == second
    assert len(first) == 64


def test_geo_fencing_allows_polish_and_blocks_premium_and_foreign(monkeypatch):
    monkeypatch.setattr(settings, "allowed_country_prefixes", "+48")
    monkeypatch.setattr(settings, "blocked_prefixes", "+4870,+4880")
    check_geo_fencing("+48500100200")
    with pytest.raises(SecurityError):
        check_geo_fencing("+48701234567")
    with pytest.raises(SecurityError):
        check_geo_fencing("+442071838750")


def test_turn_credentials_follow_coturn_rest_hmac(monkeypatch):
    monkeypatch.setattr(settings, "turn_ttl_seconds", 3600)
    monkeypatch.setattr(time, "time", lambda: 1_800_000_000)
    username, credential = generate_turn_credentials("agent-1")
    expected = base64.b64encode(
        hmac.new(
            reveal_secret(settings.turn_shared_secret).encode(),
            username.encode(),
            hashlib.sha1,
        ).digest()
    ).decode()
    assert username == "1800003600:agent-1"
    assert credential == expected


def test_turn_credentials_reject_invalid_ttl_and_agent():
    with pytest.raises(SecurityError):
        generate_turn_credentials("agent-1", 10)
    with pytest.raises(SecurityError):
        generate_turn_credentials("agent with spaces", 3600)


def test_ephemeral_sip_password_is_short_lived_and_signed(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 1_800_000_000)
    token = generate_ephemeral_sip_password("agent-1", 600)
    expiry, signature = token.split(".", 1)
    message = f"agent-1:{expiry}".encode()
    expected = hmac.new(
        reveal_secret(settings.sip_jwt_secret).encode(),
        message,
        hashlib.sha256,
    ).hexdigest()[:32]
    assert expiry == "1800000600"
    assert signature == expected


@pytest.mark.parametrize("agent_id", ["", "agent with space", "agent/1", "x" * 65])
def test_ephemeral_sip_rejects_invalid_agent(agent_id):
    with pytest.raises(SecurityError):
        generate_ephemeral_sip_password(agent_id)


def test_ephemeral_sip_rejects_invalid_ttl():
    with pytest.raises(SecurityError):
        generate_ephemeral_sip_password("agent-1", 1)
