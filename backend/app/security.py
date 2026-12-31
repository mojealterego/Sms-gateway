"""Security primitives for API authentication, anti-fraud and telephony tokens."""
import base64
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import socket
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from .config import reveal_secret, settings


class SecurityError(ValueError):
    """Raised when a security policy rejects an operation."""


def verify_api_key(value: str | None) -> bool:
    """Constant-time comparison against the configured API key."""
    if not value:
        return False
    return hmac.compare_digest(value, reveal_secret(settings.api_key))


def verify_callback_signature(body: bytes, signature: str | None) -> bool:
    """Verify a SHA-256 HMAC callback signature over the exact request bytes."""
    if not signature:
        return False
    supplied = signature.removeprefix("sha256=").strip().lower()
    if len(supplied) != 64:
        return False
    expected = hmac.new(
        reveal_secret(settings.internal_callback_secret).encode("utf-8"),
        body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, supplied)


def sign_webhook_payload(payload: dict[str, Any]) -> str:
    """Return a deterministic SHA-256 HMAC for a JSON-compatible payload."""
    if not isinstance(payload, dict):
        raise TypeError("Webhook payload must be a dictionary")
    raw = json.dumps(
        payload,
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        default=str,
    ).encode("utf-8")
    return hmac.new(
        reveal_secret(settings.internal_callback_secret).encode("utf-8"),
        raw,
        hashlib.sha256,
    ).hexdigest()


def validate_webhook_url(url: str) -> str:
    """Reject non-HTTPS, credential-bearing and non-public webhook destinations."""
    if not isinstance(url, str) or not url or len(url) > 2048:
        raise SecurityError("Webhook URL is empty or too long")
    parsed = urlparse(url)
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise SecurityError("Webhook must be HTTPS without credentials or fragments")
    try:
        port = parsed.port or 443
        addresses = {
            entry[4][0]
            for entry in socket.getaddrinfo(
                parsed.hostname, port, type=socket.SOCK_STREAM
            )
        }
        if not addresses:
            raise SecurityError("Webhook hostname has no address records")
        if any(not ipaddress.ip_address(address).is_global for address in addresses):
            raise SecurityError("Webhook must resolve only to public IP addresses")
    except (OSError, ValueError) as exc:
        if isinstance(exc, SecurityError):
            raise
        raise SecurityError("Webhook DNS resolution failed or URL port is invalid") from exc
    return url


def check_geo_fencing(e164_number: str) -> None:
    """Allow only configured country prefixes and reject restricted ranges."""
    if not isinstance(e164_number, str) or not e164_number:
        raise SecurityError("Destination number is required")
    if any(e164_number.startswith(prefix) for prefix in settings.blocked_prefixes_list):
        raise SecurityError("Destination belongs to a blocked premium range")
    if not any(
        e164_number.startswith(prefix) for prefix in settings.allowed_prefixes_list
    ):
        raise SecurityError("Destination is blocked by geo-fencing policy")


_RATE_LIMIT_LUA = """
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local current = tonumber(redis.call('GET', KEYS[1]) or '0')
if current + cost > limit then
    return 0
end
current = redis.call('INCRBY', KEYS[1], cost)
redis.call('EXPIRE', KEYS[1], window + 5)
return current
"""

_SPEND_LUA = """
local current = tonumber(redis.call('GET', KEYS[1]) or '0')
local added = tonumber(ARGV[1])
local cap = tonumber(ARGV[2])
if current + added > cap then
    return 0
end
current = redis.call('INCRBY', KEYS[1], added)
redis.call('EXPIRE', KEYS[1], 90000)
return current
"""


async def enforce_sms_rate_limits(
    tenant_id: str,
    client_ip: str,
    recipient_e164: str,
    parts_count: int,
) -> None:
    """Atomically enforce per-IP, per-recipient and daily spend limits.

    Costs are stored as integer micro-PLN to avoid floating-point accounting.
    Any Redis failure is fail-closed in production. Earlier reservations are
    intentionally not refunded when a later guard rejects the request; callers
    should invoke this once per idempotent SMS submission.
    """
    if not tenant_id or len(tenant_id) > 128:
        raise SecurityError("Invalid tenant identifier")
    if not client_ip or len(client_ip) > 64:
        raise SecurityError("Invalid client IP")
    if not isinstance(parts_count, int) or isinstance(parts_count, bool) or not 1 <= parts_count <= 10:
        raise SecurityError("SMS parts count must be between 1 and 10")

    redis_client = None
    try:
        from .db import get_redis

        redis_client = get_redis()
        now = int(time.time())
        minute_bucket = now // 60
        hour_bucket = now // 3600
        day_bucket = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%d")
        ip_key = f"security:rl:ip:{client_ip}:{minute_bucket}"
        recipient_key = f"security:rl:recipient:{tenant_id}:{recipient_e164}:{hour_bucket}"
        spend_key = f"security:spend:{tenant_id}:{day_bucket}"

        ip_result = await redis_client.eval(
            _RATE_LIMIT_LUA, 1, ip_key, now, 60,
            settings.max_sms_per_ip_minute, 1,
        )
        if int(ip_result) == 0:
            raise SecurityError("Per-IP SMS rate limit exceeded")

        recipient_result = await redis_client.eval(
            _RATE_LIMIT_LUA, 1, recipient_key, now, 3600,
            settings.max_sms_per_recipient_hour, 1,
        )
        if int(recipient_result) == 0:
            raise SecurityError("Per-recipient hourly SMS limit exceeded")

        # Integer micro-PLN: 1 PLN = 1,000,000 micro-PLN.
        unit_cost = int(round(settings.estimated_sms_unit_cost_pln * 1_000_000))
        added_cost = unit_cost * parts_count
        cap = int(round(settings.daily_spend_cap_pln * 1_000_000))
        spend_result = await redis_client.eval(
            _SPEND_LUA, 1, spend_key, added_cost, cap,
        )
        if int(spend_result) == 0:
            raise SecurityError("Daily SMS spend cap exceeded")
    except SecurityError:
        raise
    except Exception as exc:
        if settings.app_env == "production":
            raise SecurityError("SMS anti-fraud service unavailable; request blocked") from exc
        # Development/test can run without Redis. No local fallback is used
        # because it would give a false impression of distributed enforcement.
        return


def generate_turn_credentials(
    agent_id: str,
    ttl_seconds: int | None = None,
) -> tuple[str, str]:
    """Generate coturn REST credentials using the shared-secret HMAC-SHA1 scheme."""
    if (
        not isinstance(agent_id, str)
        or not agent_id
        or len(agent_id) > 64
        or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for char in agent_id)
    ):
        raise SecurityError("Invalid TURN agent identifier")
    ttl = settings.turn_ttl_seconds if ttl_seconds is None else ttl_seconds
    if not isinstance(ttl, int) or isinstance(ttl, bool) or not 300 <= ttl <= 86400:
        raise SecurityError("TURN credential TTL must be between 300 and 86400 seconds")
    expiry = int(time.time()) + ttl
    username = f"{expiry}:{agent_id}"
    digest = hmac.new(
        reveal_secret(settings.turn_shared_secret).encode("utf-8"),
        username.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    return username, base64.b64encode(digest).decode("ascii")


def generate_sip_digest_ha1(username: str, domain: str, password: str) -> tuple[str, str]:
    """Return RFC 2617 HA1 and HA1b digests for Kamailio auth_db.

    MD5 is used only because SIP Digest authentication requires the HA1 format;
    plaintext SIP passwords are never persisted in the database.
    """
    token_pattern = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
    domain_pattern = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
    if not isinstance(username, str) or not token_pattern.fullmatch(username):
        raise SecurityError("Invalid SIP digest username")
    if not isinstance(domain, str) or not domain_pattern.fullmatch(domain):
        raise SecurityError("Invalid SIP digest realm")
    if not isinstance(password, str) or not password or any(ch in password for ch in "\r\n\x00"):
        raise SecurityError("Invalid SIP digest password")

    ha1_source = f"{username}:{domain}:{password}".encode("utf-8")
    ha1b_source = f"{username}@{domain}:{domain}:{password}".encode("utf-8")
    ha1 = hashlib.md5(ha1_source, usedforsecurity=False).hexdigest()
    ha1b = hashlib.md5(ha1b_source, usedforsecurity=False).hexdigest()
    return ha1, ha1b


def generate_ephemeral_sip_password(
    agent_id: str,
    ttl_seconds: int = 3600,
) -> str:
    """Generate a short-lived HMAC token for a SIP agent session."""
    if (
        not isinstance(agent_id, str)
        or not agent_id
        or len(agent_id) > 64
        or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for char in agent_id)
    ):
        raise SecurityError("Invalid SIP agent identifier")
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or not 60 <= ttl_seconds <= 86400:
        raise SecurityError("SIP credential TTL must be between 60 and 86400 seconds")
    expiry = int(time.time()) + ttl_seconds
    message = f"{agent_id}:{expiry}".encode("utf-8")
    signature = hmac.new(
        reveal_secret(settings.sip_jwt_secret).encode("utf-8"),
        message,
        hashlib.sha256,
    ).hexdigest()[:32]
    return f"{expiry}.{signature}"


class SlidingWindowLimiter:
    """Redis-backed sliding window with a local test-only fallback."""

    LUA = """
    redis.call('ZREMRANGEBYSCORE',KEYS[1],0,tonumber(ARGV[1])-tonumber(ARGV[2]))
    local n=redis.call('ZCARD',KEYS[1])
    if n>=tonumber(ARGV[3]) then return 0 end
    redis.call('ZADD',KEYS[1],ARGV[1],ARGV[4])
    redis.call('EXPIRE',KEYS[1],tonumber(ARGV[2])+2)
    return 1
    """

    def __init__(self, redis: Any | None):
        self.redis = redis
        self.local_hits: dict[str, list[float]] = {}

    async def check(self, key: str) -> None:
        now = time.time()
        if self.redis is None or settings.app_env == "test":
            recent = [
                item for item in self.local_hits.get(key, [])
                if item > now - settings.sms_rate_window_seconds
            ]
            if len(recent) >= settings.sms_rate_limit:
                raise SecurityError("Rate limit exceeded")
            self.local_hits[key] = recent + [now]
            return
        try:
            ok = await self.redis.eval(
                self.LUA, 1, "rl:" + key, now,
                settings.sms_rate_window_seconds,
                settings.sms_rate_limit, secrets.token_hex(16),
            )
        except Exception as exc:
            if settings.app_env == "production":
                raise SecurityError("Rate limiter unavailable; request blocked") from exc
            return
        if int(ok) != 1:
            raise SecurityError("Rate limit exceeded")


class BudgetGuard:
    """Monthly budget breaker using atomic integer micro-PLN accounting."""

    LUA = """
    local current=tonumber(redis.call('GET',KEYS[1]) or '0')
    if current+tonumber(ARGV[1])>tonumber(ARGV[2]) then return 0 end
    current=current+tonumber(ARGV[1]); redis.call('SET',KEYS[1],current,'EX',2678400); return current
    """

    def __init__(self, redis: Any | None):
        self.redis = redis

    async def reserve(self, tenant: str, parts: int) -> None:
        if not isinstance(parts, int) or isinstance(parts, bool) or not 1 <= parts <= 10:
            raise SecurityError("SMS parts count must be between 1 and 10")
        if self.redis is None or settings.app_env == "test":
            return
        period = datetime.now(timezone.utc).strftime("%Y%m")
        try:
            result = await self.redis.eval(
                self.LUA, 1, "budget:" + tenant + ":" + period,
                settings.sms_cost_micropln * parts,
                settings.sms_monthly_budget * 1_000_000,
            )
        except Exception as exc:
            if settings.app_env == "production":
                raise SecurityError("Budget breaker unavailable; request blocked") from exc
            return
        if int(result) == 0:
            raise SecurityError("Monthly SMS budget limit reached")
