import hashlib
import hmac
import socket
import pytest
from app.security import SecurityError,SlidingWindowLimiter,validate_webhook_url,verify_callback_signature
from app.config import settings

def test_callback_hmac_accepts_exact_body():
    body=b'{"message_id":"sms-1"}'
    signature=hmac.new(settings.internal_callback_secret.encode(),body,hashlib.sha256).hexdigest()
    assert verify_callback_signature(body,"sha256="+signature)

def test_callback_hmac_rejects_wrong_body_and_missing_signature():
    body=b'{"message_id":"sms-1"}'
    assert not verify_callback_signature(body,None)
    assert not verify_callback_signature(body,"sha256="+"0"*64)

def test_webhook_rejects_http_and_credentials():
    with pytest.raises(SecurityError):
        validate_webhook_url("http://example.com/hook")
    with pytest.raises(SecurityError):
        validate_webhook_url("https://user:pass@example.com/hook")

def test_webhook_rejects_private_dns(monkeypatch):
    def private_lookup(*args,**kwargs):
        return [(socket.AF_INET,socket.SOCK_STREAM,6,"",("127.0.0.1",443))]
    monkeypatch.setattr(socket,"getaddrinfo",private_lookup)
    with pytest.raises(SecurityError):
        validate_webhook_url("https://attacker.example/hook")

@pytest.mark.asyncio
async def test_local_sliding_window_limiter_blocks_over_limit(monkeypatch):
    monkeypatch.setattr(settings,"app_env","test")
    monkeypatch.setattr(settings,"sms_rate_limit",2)
    limiter=SlidingWindowLimiter(None)
    await limiter.check("tenant:+48500100200")
    await limiter.check("tenant:+48500100200")
    with pytest.raises(SecurityError):
        await limiter.check("tenant:+48500100200")
