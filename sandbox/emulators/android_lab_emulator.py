"""Deterministic Android/LTE SMS gateway emulator for offline contract tests.

This module is intentionally an in-process emulator. It never contacts an operator,
WhatsApp, Skype, Stripe or Twilio. It produces the exact signed callback material
that the production Android webhook receiver expects.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Callable


class LabFailure(StrEnum):
    NONE = "none"
    REJECT_4XX = "reject_4xx"
    SERVER_5XX = "server_5xx"
    TIMEOUT_BEFORE_ACCEPT = "timeout_before_accept"
    TIMEOUT_AFTER_ACCEPT = "timeout_after_accept"


class LabEvent(StrEnum):
    SENT = "sms:sent"
    DELIVERED = "sms:delivered"
    FAILED = "sms:failed"
    RECEIVED = "sms:received"


@dataclass(frozen=True)
class LabMessage:
    message_id: str
    recipient_e164: str
    body: str
    sim_number: int
    provider_message_id: str


@dataclass(frozen=True)
class SignedWebhook:
    event_id: str
    device_id: str
    event: LabEvent
    timestamp: int
    body: bytes
    signature: str

    @property
    def headers(self) -> dict[str, str]:
        return {
            "X-Timestamp": str(self.timestamp),
            "X-Signature": self.signature,
            "Content-Type": "application/json",
        }


@dataclass
class AndroidLabEmulator:
    device_id: str
    webhook_secret: bytes
    clock: Callable[[], int]
    sim_slots: tuple[int, ...] = (1, 2, 3)
    failure: LabFailure = LabFailure.NONE
    _messages: dict[str, LabMessage] = field(default_factory=dict)
    _events: list[SignedWebhook] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.device_id:
            raise ValueError("device_id is required")
        if not self.webhook_secret:
            raise ValueError("webhook_secret is required")
        if not self.sim_slots or any(slot < 1 for slot in self.sim_slots):
            raise ValueError("sim_slots must contain positive SIM numbers")

    def send_sms(
        self,
        *,
        message_id: str,
        recipient_e164: str,
        body: str,
        sim_number: int,
    ) -> LabMessage:
        try:
            canonical_id = str(uuid.UUID(message_id))
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValueError("message_id must be a canonical UUID") from exc
        if canonical_id != message_id:
            raise ValueError("message_id must be a canonical UUID")
        if not recipient_e164.startswith("+") or len(recipient_e164) > 16:
            raise ValueError("recipient_e164 must be a bounded E.164 value")
        if not body or len(body) > 4096:
            raise ValueError("body must contain 1-4096 characters")
        if sim_number not in self.sim_slots:
            raise ValueError("sim_number is not enabled in the lab fixture")
        if self.failure is LabFailure.REJECT_4XX:
            raise RuntimeError("LAB_REJECTED_BEFORE_ACCEPT")
        if self.failure is LabFailure.TIMEOUT_BEFORE_ACCEPT:
            raise TimeoutError("LAB_TIMEOUT_BEFORE_ACCEPT")

        provider_id = f"LAB-{canonical_id}"
        message = LabMessage(
            message_id=canonical_id,
            recipient_e164=recipient_e164,
            body=body,
            sim_number=sim_number,
            provider_message_id=provider_id,
        )
        self._messages[canonical_id] = message
        if self.failure is LabFailure.SERVER_5XX:
            raise RuntimeError("LAB_SERVER_ERROR_AFTER_ACCEPT")
        if self.failure is LabFailure.TIMEOUT_AFTER_ACCEPT:
            raise TimeoutError("LAB_TIMEOUT_AFTER_ACCEPT")
        return message

    def emit(self, message_id: str, event: LabEvent, *, reason: str | None = None) -> SignedWebhook:
        message = self._messages.get(message_id)
        if message is None:
            raise KeyError("unknown lab message")
        event_id = self._event_id(message_id, event, len(self._events))
        payload: dict[str, Any] = {
            "id": message.message_id,
            "messageId": message.provider_message_id,
            "event": event.value,
            "deviceId": self.device_id,
            "simNumber": message.sim_number,
        }
        if reason is not None:
            payload["reason"] = reason
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        timestamp = int(self.clock())
        signature = hmac.new(
            self.webhook_secret,
            f"{timestamp}.".encode("ascii") + body,
            hashlib.sha256,
        ).hexdigest()
        callback = SignedWebhook(
            event_id=event_id,
            device_id=self.device_id,
            event=event,
            timestamp=timestamp,
            body=body,
            signature=signature,
        )
        self._events.append(callback)
        return callback

    def replay(self, event_id: str) -> SignedWebhook:
        for event in self._events:
            if event.event_id == event_id:
                return event
        raise KeyError("unknown lab event")

    def events(self) -> tuple[SignedWebhook, ...]:
        return tuple(self._events)

    def _event_id(self, message_id: str, event: LabEvent, sequence: int) -> str:
        digest = hashlib.sha256(
            f"{self.device_id}:{message_id}:{event.value}:{sequence}".encode("utf-8")
        ).hexdigest()[:32]
        return f"lab-{digest}"
