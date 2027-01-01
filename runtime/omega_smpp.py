"""Strict SMPP v3.4 boundary used by the local Kannel-equivalent gateway."""
from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum


class SmppError(ValueError):
    pass


class Command(IntEnum):
    BIND_TRANSCEIVER = 0x00000009
    BIND_TRANSCEIVER_RESP = 0x80000009
    SUBMIT_SM = 0x00000004
    SUBMIT_SM_RESP = 0x80000004
    DELIVER_SM = 0x00000005
    DELIVER_SM_RESP = 0x80000005
    ENQUIRE_LINK = 0x00000015
    ENQUIRE_LINK_RESP = 0x80000015
    UNBIND = 0x00000006
    UNBIND_RESP = 0x80000006


@dataclass(frozen=True)
class Pdu:
    command: Command
    status: int
    sequence: int
    body: bytes

    def encode(self) -> bytes:
        return struct.pack("!IIII", 16 + len(self.body), int(self.command), self.status, self.sequence) + self.body


def c_octet(value: str, *, max_bytes: int = 16) -> bytes:
    encoded = value.encode("ascii")
    if len(encoded) > max_bytes or b"\x00" in encoded:
        raise SmppError("invalid C-Octet string")
    return encoded + b"\x00"


def decode_pdu(data: bytes) -> Pdu:
    if len(data) < 16:
        raise SmppError("SMPP PDU shorter than header")
    length, command, status, sequence = struct.unpack("!IIII", data[:16])
    if length != len(data) or length < 16 or length > 16 * 1024:
        raise SmppError("invalid command_length")
    try:
        command_value = Command(command)
    except ValueError as exc:
        raise SmppError("unsupported SMPP command") from exc
    return Pdu(command_value, status, sequence, data[16:])


def bind_transceiver(system_id: str, password: str, sequence: int = 1) -> Pdu:
    if not 1 <= len(password.encode("ascii")) <= 8:
        raise SmppError("wire password must be 1..8 ASCII octets")
    # system_type, interface_version, addr_ton, addr_npi, address_range
    return Pdu(Command.BIND_TRANSCEIVER, 0, sequence, c_octet(system_id, max_bytes=16) + c_octet(password, max_bytes=8) + b"\x00\x34\x00\x00\x00")


def submit_sm(source: str, destination: str, text: str, sequence: int = 1) -> Pdu:
    if not source or not destination or not text or len(text) > 1600:
        raise SmppError("invalid submit_sm values")
    encoded = text.encode("utf-8")
    if len(encoded) > 254:
        raise SmppError("short_message must fit one SMPP PDU; use UDH segmentation for longer text")
    body = (
        c_octet("")  # service_type
        + b"\x01\x01" + c_octet(source, max_bytes=21)  # TON/NPI + source_addr
        + b"\x01\x01" + c_octet(destination, max_bytes=21)  # TON/NPI + destination_addr
        + b"\x00\x00\x00" + c_octet("") + c_octet("")  # esm/protocol/priority + schedule/validity
        + b"\x01\x00\x00\x00"  # registered_delivery, replace, data_coding, sm_default_msg_id
        + bytes([len(encoded)]) + encoded
    )
    return Pdu(Command.SUBMIT_SM, 0, sequence, body)


def _read_c_octet(body: bytes, offset: int, maximum: int) -> tuple[str, int]:
    end = body.find(b"\x00", offset)
    if end < offset or end - offset > maximum:
        raise SmppError("malformed SMPP C-Octet field")
    try:
        value = body[offset:end].decode("ascii")
    except UnicodeDecodeError as exc:
        raise SmppError("SMPP C-Octet field is not ASCII") from exc
    return value, end + 1


def parse_submit_sm(pdu: Pdu) -> tuple[str, str, str]:
    if pdu.command is not Command.SUBMIT_SM:
        raise SmppError("PDU is not submit_sm")
    body = pdu.body
    offset = 0
    _service, offset = _read_c_octet(body, offset, 6)
    if len(body) < offset + 2:
        raise SmppError("truncated submit_sm address flags")
    offset += 2
    source, offset = _read_c_octet(body, offset, 21)
    if len(body) < offset + 2:
        raise SmppError("truncated submit_sm destination flags")
    offset += 2
    destination, offset = _read_c_octet(body, offset, 21)
    if len(body) < offset + 10:
        raise SmppError("truncated submit_sm tail")
    offset += 9  # esm, protocol, priority, schedule, validity, registered, replace, coding, default id
    length = body[offset]
    offset += 1
    if length > len(body) - offset:
        raise SmppError("short_message length exceeds PDU")
    try:
        text = body[offset:offset + length].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SmppError("short_message is not valid UTF-8") from exc
    return source, destination, text
