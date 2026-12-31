"""Deterministyczne, userspace'owe odpowiedniki profili bez fizycznego drivera.

To są emulatory protokołów i kontraktów aplikacyjnych: generują zdarzenia,
koperty, identyfikatory i audyt bez dostępu do radia, mikrofonu, kamery,
klawiatury, modemu operatora ani sieci SS7. Dzięki temu można testować routing
i integrację na każdym hoście, także bez Docker Engine.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

from .communication_catalog import PROFILES, IntegrationMode, get_profile


class EmulatorError(ValueError):
    pass


@dataclass(frozen=True)
class VirtualEnvelope:
    event_id: str
    profile: str
    payload_kind: str
    sender: str
    recipient: str
    payload: dict[str, Any]
    timestamp: int
    signature: str


class CommunicationEmulator:
    """One deterministic virtual bus replacing hardware/driver I/O in tests."""

    def __init__(self, *, secret: bytes = b"sms-gateway-local-emulator-secret-32") -> None:
        if len(secret) < 32:
            raise ValueError("emulator secret must contain at least 32 bytes")
        self._secret = secret
        self._counter = 0
        self._events: list[VirtualEnvelope] = []

    @property
    def events(self) -> tuple[VirtualEnvelope, ...]:
        return tuple(self._events)

    def profiles(self) -> list[str]:
        return [profile.key for profile in PROFILES if profile.mode != IntegrationMode.ACTIVE]

    def emit(
        self,
        *,
        profile: str,
        payload_kind: str,
        payload: dict[str, Any],
        sender: str = "virtual-sender",
        recipient: str = "virtual-recipient",
    ) -> dict[str, Any]:
        row = get_profile(profile)
        if row["mode"] == IntegrationMode.ACTIVE.value:
            raise EmulatorError("active profiles must use their production driver contract")
        if payload_kind not in {"metadata", "sms", "mo", "dlr", "voice_signal", "webhook"}:
            raise EmulatorError("unsupported payload kind")
        if not isinstance(payload, dict) or len(json.dumps(payload, ensure_ascii=False)) > 64 * 1024:
            raise EmulatorError("payload must be a JSON object up to 64 KiB")
        self._counter += 1
        event_id = f"virtual-{self._counter:08d}"
        timestamp = int(time.time())
        body = {
            "event_id": event_id,
            "profile": row["key"],
            "payload_kind": payload_kind,
            "sender": sender,
            "recipient": recipient,
            "payload": payload,
            "timestamp": timestamp,
        }
        raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        signature = hmac.new(self._secret, raw, hashlib.sha256).hexdigest()
        envelope = VirtualEnvelope(signature=signature, **body)
        self._events.append(envelope)
        return {**body, "signature": signature, "mode": "simulator", "hardware_access": False}

    def verify(self, event: dict[str, Any]) -> bool:
        signature = str(event.get("signature", ""))
        body = {key: event[key] for key in ("event_id", "profile", "payload_kind", "sender", "recipient", "payload", "timestamp") if key in event}
        raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        return hmac.compare_digest(signature, hmac.new(self._secret, raw, hashlib.sha256).hexdigest())


local_communication_emulator = CommunicationEmulator()
