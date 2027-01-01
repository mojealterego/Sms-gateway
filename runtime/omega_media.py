"""Omega media/session core: deterministic FreeSWITCH-equivalent domain layer."""

from __future__ import annotations

import secrets
import time
import uuid
from dataclasses import dataclass, field
from enum import StrEnum


class MediaError(ValueError):
    pass


class MediaState(StrEnum):
    NEW = "NEW"
    NEGOTIATING = "NEGOTIATING"
    ACTIVE = "ACTIVE"
    ENDED = "ENDED"


SUPPORTED_CODECS = ("opus", "PCMA", "PCMU")


@dataclass
class MediaSession:
    session_id: str
    caller: str
    callee: str
    codec: str
    state: MediaState = MediaState.NEW
    packets: int = 0
    lost_packets: int = 0
    jitter_ms: float = 0.0
    created_ns: int = field(default_factory=time.time_ns)


class OmegaMediaCore:
    def __init__(self, *, allow_recording: bool = False) -> None:
        self.allow_recording = allow_recording
        self.sessions: dict[str, MediaSession] = {}

    def create_session(self, caller: str, callee: str, offered_codecs: list[str]) -> MediaSession:
        codec = next((item for item in SUPPORTED_CODECS if item in offered_codecs), None)
        if not codec:
            raise MediaError("no mutually supported codec")
        session = MediaSession(secrets.token_hex(16), caller, callee, codec, MediaState.NEGOTIATING)
        self.sessions[session.session_id] = session
        return session

    def activate(self, session_id: str) -> MediaSession:
        session = self._get(session_id)
        if session.state is not MediaState.NEGOTIATING:
            raise MediaError("only negotiating sessions can be activated")
        session.state = MediaState.ACTIVE
        return session

    def update_rtp(self, session_id: str, *, packets: int, lost_packets: int, jitter_ms: float) -> dict[str, float | int]:
        session = self._get(session_id)
        if session.state is not MediaState.ACTIVE or packets < 0 or lost_packets < 0 or lost_packets > packets:
            raise MediaError("invalid RTP update")
        session.packets += packets
        session.lost_packets += lost_packets
        session.jitter_ms = max(0.0, float(jitter_ms))
        total = session.packets + session.lost_packets
        return {"packets": session.packets, "lost_packets": session.lost_packets, "loss_pct": round(session.lost_packets / total * 100, 4) if total else 0.0, "jitter_ms": session.jitter_ms}

    def end(self, session_id: str) -> MediaSession:
        session = self._get(session_id)
        if session.state is MediaState.ENDED:
            raise MediaError("media session is already ended")
        session.state = MediaState.ENDED
        return session

    def _get(self, session_id: str) -> MediaSession:
        if session_id not in self.sessions:
            raise MediaError("media session not found")
        return self.sessions[session_id]
