"""Userspace capability tokens for the Omega privileged host.

OMEGA_CAP_NET_ADMIN is an authorization capability, not a Linux kernel bit. It
can only be consumed by omega_privileged_host through its Unix socket.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Iterable


class CapabilityError(ValueError):
    pass


@dataclass(frozen=True)
class CapabilityClaims:
    subject: str
    scopes: tuple[str, ...]
    resource: str
    issued_at: int
    expires_at: int
    nonce: str


class CapabilityAuthority:
    VERSION = "omega-cap-v1"

    def __init__(self, secret: bytes, *, clock=time.time) -> None:
        if len(secret) < 32:
            raise ValueError("capability secret must contain at least 32 bytes")
        self.secret = secret
        self.clock = clock
        self._revoked: set[str] = set()

    def issue(
        self,
        *,
        subject: str,
        scopes: Iterable[str],
        resource: str,
        ttl_seconds: int = 300,
    ) -> str:
        if not subject or not resource or ttl_seconds < 1 or ttl_seconds > 3600:
            raise CapabilityError("invalid capability claims")
        normalized = tuple(sorted({str(scope) for scope in scopes}))
        if not normalized or any(not scope or " " in scope for scope in normalized):
            raise CapabilityError("capability scopes are invalid")
        issued_at = int(self.clock())
        claims = {
            "subject": subject,
            "scopes": list(normalized),
            "resource": resource,
            "issued_at": issued_at,
            "expires_at": issued_at + ttl_seconds,
            "nonce": secrets.token_hex(24),
        }
        return self._encode(claims)

    def verify(
        self,
        token: str,
        *,
        required_scope: str,
        resource: str,
    ) -> CapabilityClaims:
        claims = self._decode(token)
        if claims.nonce in self._revoked:
            raise CapabilityError("capability is revoked")
        now = int(self.clock())
        if claims.issued_at > now + 5 or claims.expires_at < now:
            raise CapabilityError("capability is expired or not yet valid")
        if required_scope not in claims.scopes:
            raise CapabilityError("capability scope is insufficient")
        if claims.resource != resource:
            raise CapabilityError("capability resource mismatch")
        return claims

    def revoke(self, token: str) -> None:
        claims = self._decode(token)
        self._revoked.add(claims.nonce)

    def _encode(self, claims: dict[str, object]) -> str:
        payload = self._b64(json.dumps(claims, sort_keys=True, separators=(",", ":")).encode())
        signature = hmac.new(
            self.secret,
            f"{self.VERSION}.{payload}".encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        return f"{self.VERSION}.{payload}.{signature}"

    def _decode(self, token: str) -> CapabilityClaims:
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != self.VERSION:
            raise CapabilityError("malformed capability")
        payload, signature = parts[1], parts[2]
        expected = hmac.new(
            self.secret,
            f"{self.VERSION}.{payload}".encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise CapabilityError("invalid capability signature")
        try:
            values = json.loads(base64.urlsafe_b64decode(payload + "==="))
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise CapabilityError("invalid capability payload") from exc
        if not isinstance(values, dict):
            raise CapabilityError("invalid capability claims")
        try:
            scopes = tuple(str(item) for item in values["scopes"])
            return CapabilityClaims(
                subject=str(values["subject"]),
                scopes=scopes,
                resource=str(values["resource"]),
                issued_at=int(values["issued_at"]),
                expires_at=int(values["expires_at"]),
                nonce=str(values["nonce"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise CapabilityError("incomplete capability claims") from exc

    @staticmethod
    def _b64(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


OMEGA_CAP_NET_ADMIN = "omega.net.admin"
