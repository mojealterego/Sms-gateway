"""Auditable SMPP v3.4 primitives used by the gateway boundary."""

from __future__ import annotations

import struct
from dataclasses import dataclass


class SmppCodecError(ValueError):
    pass


SMPP_PASSWORD_MAX = 8
COMMAND_SUBMIT_SM = 0x00000004
COMMAND_DELIVER_SM = 0x00000005


def validate_wire_password(password: str) -> str:
    if not isinstance(password, str) or not 1 <= len(password.encode("ascii", errors="ignore")) <= SMPP_PASSWORD_MAX:
        raise SmppCodecError("SMPP wire password must be 1..8 ASCII octets")
    if any(ord(char) < 0x21 or ord(char) > 0x7E for char in password):
        raise SmppCodecError("SMPP wire password contains a non-printable character")
    return password


def encode_header(command_id: int, sequence: int, body_length: int = 0, status: int = 0) -> bytes:
    if not 0 <= sequence <= 0xFFFFFFFF or not 0 <= command_id <= 0xFFFFFFFF:
        raise SmppCodecError("invalid SMPP header value")
    return struct.pack("!IIII", 16 + body_length, command_id, status, sequence)


@dataclass(frozen=True)
class SmppMessage:
    command_id: int
    sequence: int
    body: bytes


def decode_pdu(data: bytes) -> SmppMessage:
    if len(data) < 16:
        raise SmppCodecError("SMPP PDU is shorter than the header")
    length, command_id, _status, sequence = struct.unpack("!IIII", data[:16])
    if length != len(data) or length < 16 or length > 16 * 1024:
        raise SmppCodecError("invalid SMPP command_length")
    if command_id not in {COMMAND_SUBMIT_SM, COMMAND_DELIVER_SM}:
        raise SmppCodecError("unsupported SMPP message for this boundary")
    return SmppMessage(command_id, sequence, data[16:])
