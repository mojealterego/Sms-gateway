"""Omega Kannel-equivalent SMPP transceiver boundary."""

from __future__ import annotations

import argparse
import asyncio
import struct
import uuid
from dataclasses import dataclass

try:
    from .omega_postgres import OmegaPostgres
except ImportError:
    from omega_postgres import OmegaPostgres


CMD_BIND_TRANSCEIVER = 0x00000009
CMD_BIND_TRANSCEIVER_RESP = 0x80000009
CMD_SUBMIT_SM = 0x00000004
CMD_SUBMIT_SM_RESP = 0x80000004
CMD_ENQUIRE_LINK = 0x00000015
CMD_ENQUIRE_LINK_RESP = 0x80000015
CMD_UNBIND = 0x00000006
CMD_UNBIND_RESP = 0x80000006


@dataclass(frozen=True)
class SubmittedSms:
    message_id: str
    source: str
    destination: str
    body: str


def _cstring(data: bytes, offset: int) -> tuple[str, int]:
    end = data.find(b"\x00", offset)
    if end < offset:
        raise ValueError("malformed SMPP C-Octet string")
    return data[offset:end].decode("ascii"), end + 1


class OmegaKannelGateway:
    def __init__(self, database: OmegaPostgres, *, credentials: dict[str, str]) -> None:
        self.database = database
        self.credentials = credentials
        self.submissions: list[SubmittedSms] = []

    def bind(self, system_id: str, password: str) -> bool:
        return bool(system_id and self.credentials.get(system_id) == password)

    def submit(self, source: str, destination: str, body: str) -> SubmittedSms:
        if not source or not destination or not body or len(body) > 1600:
            raise ValueError("invalid SMS submission")
        message = SubmittedSms(str(uuid.uuid4()), source, destination, body)
        self.submissions.append(message)
        return message


class _SmppProtocol(asyncio.Protocol):
    def __init__(self, gateway: OmegaKannelGateway) -> None:
        self.gateway = gateway
        self.transport: asyncio.Transport | None = None
        self.buffer = bytearray()
        self.bound = False
        self.system_id = ""

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def data_received(self, data: bytes) -> None:
        self.buffer.extend(data)
        while len(self.buffer) >= 16:
            length = struct.unpack("!I", self.buffer[:4])[0]
            if length < 16 or length > 16 * 1024:
                self.transport.close() if self.transport else None
                return
            if len(self.buffer) < length:
                return
            pdu = bytes(self.buffer[:length])
            del self.buffer[:length]
            self._handle(pdu)

    def _send(self, command: int, status: int, sequence: int, body: bytes = b"") -> None:
        if self.transport:
            self.transport.write(struct.pack("!IIII", 16 + len(body), command, status, sequence) + body)

    def _handle(self, pdu: bytes) -> None:
        _length, command, _status, sequence = struct.unpack("!IIII", pdu[:16])
        body = pdu[16:]
        try:
            if command == CMD_BIND_TRANSCEIVER:
                system_id, offset = _cstring(body, 0)
                password, _ = _cstring(body, offset + 16)  # skip system_type + mode/interface fields
                self.bound = self.gateway.bind(system_id, password)
                self.system_id = system_id
                self._send(CMD_BIND_TRANSCEIVER_RESP, 0 if self.bound else 0x0000000D, sequence, b"omega-kannel\x00")
            elif command == CMD_SUBMIT_SM and self.bound:
                source, offset = _cstring(body, 0)
                destination, offset = _cstring(body, offset + 2)
                message = self.gateway.submit(source, destination, body[offset:].split(b"\x00", 1)[-1].decode("utf-8", errors="replace"))
                self._send(CMD_SUBMIT_SM_RESP, 0, sequence, message.message_id.encode() + b"\x00")
            elif command == CMD_ENQUIRE_LINK:
                self._send(CMD_ENQUIRE_LINK_RESP, 0, sequence)
            elif command == CMD_UNBIND:
                self._send(CMD_UNBIND_RESP, 0, sequence)
                if self.transport:
                    self.transport.close()
            else:
                self._send(command | 0x80000000, 0x00000005, sequence)
        except (ValueError, UnicodeError):
            self._send(command | 0x80000000, 0x0000000A, sequence)


async def _main(args: argparse.Namespace) -> None:
    database = OmegaPostgres(args.database)
    gateway = OmegaKannelGateway(database, credentials={args.system_id: args.password})
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_server(lambda: _SmppProtocol(gateway), args.host, args.port)
    print(f"omega-kannel listening on {args.host}:{args.port}", flush=True)
    try:
        await asyncio.Future()
    finally:
        transport.close()
        await transport.wait_closed()
        database.close()


def main() -> int:
    parser = argparse.ArgumentParser(prog="omega-kannel")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=2775)
    parser.add_argument("--database", default=".omega-engine/kannel.db")
    parser.add_argument("--system-id", default="omega-esme")
    parser.add_argument("--password", default="omega123")
    try:
        asyncio.run(_main(parser.parse_args()))
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
