"""RTP and authenticated SRTP-compatible media primitives."""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class RtpError(ValueError):
    pass


@dataclass(frozen=True)
class RtpPacket:
    sequence: int
    timestamp: int
    ssrc: int
    payload_type: int
    payload: bytes
    marker: bool = False


def encode_rtp(packet: RtpPacket) -> bytes:
    if not 0 <= packet.sequence <= 0xFFFF or not 0 <= packet.timestamp <= 0xFFFFFFFF or not 0 <= packet.ssrc <= 0xFFFFFFFF:
        raise RtpError("RTP header value out of range")
    if not 0 <= packet.payload_type <= 127:
        raise RtpError("RTP payload type out of range")
    first = 0x80
    second = (0x80 if packet.marker else 0) | packet.payload_type
    return struct.pack("!BBHII", first, second, packet.sequence, packet.timestamp, packet.ssrc) + packet.payload


def decode_rtp(data: bytes) -> RtpPacket:
    if len(data) < 12 or data[0] >> 6 != 2:
        raise RtpError("invalid RTP v2 packet")
    first, second, sequence, timestamp, ssrc = struct.unpack("!BBHII", data[:12])
    offset = 12 + (first & 0x0F) * 4
    if first & 0x10:
        if len(data) < offset + 4:
            raise RtpError("truncated RTP extension")
        extension_words = struct.unpack("!H", data[offset + 2:offset + 4])[0]
        offset += 4 + extension_words * 4
    if len(data) < offset:
        raise RtpError("truncated RTP CSRC/extension area")
    return RtpPacket(sequence, timestamp, ssrc, second & 0x7F, data[offset:], bool(second & 0x80))


class SrtpContext:
    """AES-GCM authenticated RTP envelope; does not claim SRTP wire parity."""

    def __init__(self, key: bytes, salt: bytes) -> None:
        if len(key) not in {16, 24, 32} or len(salt) != 12:
            raise ValueError("AES-GCM key must be 16/24/32 bytes and salt must be 12 bytes")
        self._aead = AESGCM(key)
        self._salt = salt
        self._seen: set[tuple[int, int]] = set()

    def _nonce(self, packet: RtpPacket) -> bytes:
        nonce = bytearray(self._salt)
        nonce[4:8] = packet.ssrc.to_bytes(4, "big")
        nonce[10:12] = packet.sequence.to_bytes(2, "big")
        return bytes(nonce)

    def protect(self, packet: RtpPacket) -> bytes:
        header = encode_rtp(RtpPacket(packet.sequence, packet.timestamp, packet.ssrc, packet.payload_type, b"", packet.marker))
        return header + self._aead.encrypt(self._nonce(packet), packet.payload, header)

    def unprotect(self, data: bytes) -> RtpPacket:
        header = data[:12]
        packet = decode_rtp(header)
        key = (packet.ssrc, packet.sequence)
        if key in self._seen:
            raise RtpError("SRTP replay detected")
        if len(data) < 12 + 16:
            raise RtpError("truncated authenticated RTP packet")
        payload = self._aead.decrypt(self._nonce(packet), data[12:], header)
        self._seen.add(key)
        return RtpPacket(packet.sequence, packet.timestamp, packet.ssrc, packet.payload_type, payload, packet.marker)


class RtpJitterTracker:
    def __init__(self, clock_rate: int = 8000) -> None:
        if clock_rate <= 0:
            raise ValueError("clock rate must be positive")
        self.clock_rate = clock_rate
        self.expected: int | None = None
        self.received = 0
        self.lost = 0
        self.jitter = 0.0
        self._transit: float | None = None

    def observe(self, packet: RtpPacket, arrival_seconds: float | None = None) -> dict[str, float | int]:
        arrival = time.monotonic() if arrival_seconds is None else arrival_seconds
        if self.expected is not None and packet.sequence > self.expected:
            self.lost += packet.sequence - self.expected
        self.expected = (packet.sequence + 1) & 0xFFFF
        self.received += 1
        transit = arrival * self.clock_rate - packet.timestamp
        if self._transit is not None:
            self.jitter += (abs(transit - self._transit) - self.jitter) / 16
        self._transit = transit
        total = self.received + self.lost
        return {"received": self.received, "lost": self.lost, "jitter_ms": self.jitter * 1000 / self.clock_rate, "loss_pct": self.lost * 100 / total if total else 0.0}
