"""Local SMSC core with MT, MO and DLR lifecycle."""

from __future__ import annotations

import hmac
import secrets
from dataclasses import dataclass
from enum import StrEnum


class SmscError(ValueError):
    pass


class MessageState(StrEnum):
    ACCEPTED = "ACCEPTED"
    ENROUTE = "ENROUTE"
    DELIVRD = "DELIVRD"
    UNDELIV = "UNDELIV"
    EXPIRED = "EXPIRED"


@dataclass(frozen=True)
class SmsMessage:
    message_id: str
    source: str
    destination: str
    body: str
    state: MessageState


@dataclass(frozen=True)
class MoMessage:
    message_id: str
    source: str
    destination: str
    body: str


class OmegaSmsc:
    def __init__(self, *, allowed_sources: set[str], signing_secret: bytes) -> None:
        if len(signing_secret) < 32:
            raise ValueError("SMSC signing secret must contain at least 32 bytes")
        self.allowed_sources = set(allowed_sources)
        self.signing_secret = signing_secret
        self.messages: dict[str, SmsMessage] = {}
        self.mo_messages: list[MoMessage] = []

    def submit_mt(self, source: str, destination: str, body: str, *, idempotency_key: str) -> SmsMessage:
        if idempotency_key in self.messages:
            return self.messages[idempotency_key]
        if source not in self.allowed_sources or not destination or not body or len(body) > 1600:
            raise SmscError("SMS source is not authorized or body is invalid")
        message = SmsMessage(secrets.token_hex(16), source, destination, body, MessageState.ACCEPTED)
        self.messages[idempotency_key] = message
        return message

    def mark_enroute(self, idempotency_key: str) -> SmsMessage:
        message = self._get(idempotency_key)
        return self._replace(idempotency_key, MessageState.ENROUTE)

    def mark_dlr(self, idempotency_key: str, status: MessageState) -> SmsMessage:
        if status not in {MessageState.DELIVRD, MessageState.UNDELIV, MessageState.EXPIRED}:
            raise SmscError("invalid final DLR state")
        return self._replace(idempotency_key, status)

    def ingest_mo(self, source: str, destination: str, body: str, signature: str) -> MoMessage:
        expected = hmac.new(self.signing_secret, f"{source}|{destination}|{body}".encode(), "sha256").hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise SmscError("invalid MO signature")
        message = MoMessage(secrets.token_hex(16), source, destination, body)
        self.mo_messages.append(message)
        return message

    def sign_mo(self, source: str, destination: str, body: str) -> str:
        return hmac.new(self.signing_secret, f"{source}|{destination}|{body}".encode(), "sha256").hexdigest()

    def _get(self, key: str) -> SmsMessage:
        if key not in self.messages:
            raise SmscError("message not found")
        return self.messages[key]

    def _replace(self, key: str, state: MessageState) -> SmsMessage:
        old = self._get(key)
        if old.state in {MessageState.DELIVRD, MessageState.UNDELIV, MessageState.EXPIRED}:
            raise SmscError("message already has a final DLR")
        updated = SmsMessage(old.message_id, old.source, old.destination, old.body, state)
        self.messages[key] = updated
        return updated
