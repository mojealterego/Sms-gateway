"""Omega SBC: rootless, policy-first SIP edge equivalent."""

from __future__ import annotations

import argparse
import asyncio
import re
from dataclasses import dataclass
from time import monotonic


class SbcError(ValueError):
    pass


@dataclass(frozen=True)
class SipPacket:
    method: str
    uri: str
    headers: dict[str, str]
    body: str


@dataclass(frozen=True)
class SbcDecision:
    status: int
    reason: str
    destination: str | None
    response_headers: dict[str, str]


def parse_sip_message(raw: str) -> SipPacket:
    if not isinstance(raw, str) or len(raw.encode()) > 64 * 1024:
        raise SbcError("SIP message exceeds the boundary limit")
    head, _, body = raw.partition("\r\n\r\n")
    lines = head.split("\r\n")
    if not lines or len(lines[0].split()) != 3:
        raise SbcError("malformed SIP request line")
    method, uri, version = lines[0].split()
    if version != "SIP/2.0" or method not in {"INVITE", "BYE", "CANCEL", "OPTIONS"}:
        raise SbcError("unsupported SIP method or version")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" not in line:
            raise SbcError("malformed SIP header")
        key, value = line.split(":", 1)
        key = key.strip().lower()
        if not key or key in headers:
            raise SbcError("duplicate or empty SIP header")
        headers[key] = value.strip()
    if "call-id" not in headers or "from" not in headers:
        raise SbcError("Call-ID and From are mandatory")
    return SipPacket(method, uri, headers, body)


class OmegaSbc:
    def __init__(self, *, owned_clis: set[str], dno_numbers: set[str] | None = None, rate_per_second: int = 50) -> None:
        self.owned_clis = set(owned_clis)
        self.dno_numbers = set(dno_numbers or ())
        self.rate_per_second = rate_per_second
        self._windows: dict[str, list[float]] = {}

    def _allow_rate(self, source: str) -> bool:
        now = monotonic()
        window = [stamp for stamp in self._windows.get(source, []) if stamp > now - 1]
        if len(window) >= self.rate_per_second:
            self._windows[source] = window
            return False
        window.append(now)
        self._windows[source] = window
        return True

    def route(self, raw: str, *, source: str = "loopback") -> SbcDecision:
        try:
            packet = parse_sip_message(raw)
        except SbcError as exc:
            return SbcDecision(400, str(exc), None, {})
        if not self._allow_rate(source):
            return SbcDecision(429, "Rate limit exceeded", None, {})
        if packet.method != "INVITE":
            return SbcDecision(200, "OK", None, {"Allow": "INVITE, BYE, CANCEL, OPTIONS"})
        cli_match = re.search(r"(?:sip:)?(\+[1-9][0-9]{7,14})", packet.headers["from"])
        destination_match = re.search(r"(?:sip:)?(\+[1-9][0-9]{7,14})", packet.uri)
        cli = cli_match.group(1) if cli_match else None
        destination = destination_match.group(1) if destination_match else None
        if not cli or cli not in self.owned_clis or cli in self.dno_numbers:
            return SbcDecision(403, "CLI not authorized", None, {})
        if not destination:
            return SbcDecision(484, "Address incomplete", None, {})
        return SbcDecision(100, "Trying", f"sip:{destination}@local-carrier", {
            "X-Omega-Verified-CLI": cli,
            "X-Omega-Route": "policy-authorized",
        })


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, sbc: OmegaSbc) -> None:
        self.sbc = sbc
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, address) -> None:
        try:
            result = self.sbc.route(data.decode("utf-8"), source=str(address[0]))
        except UnicodeDecodeError:
            result = SbcDecision(400, "Invalid UTF-8", None, {})
        response = f"SIP/2.0 {result.status} {result.reason}\r\nContent-Length: 0\r\n\r\n"
        if self.transport:
            self.transport.sendto(response.encode(), address)


async def _main(args: argparse.Namespace) -> None:
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: _Protocol(OmegaSbc(owned_clis=set(args.owned_cli), dno_numbers=set(args.dno)),),
        local_addr=(args.host, args.port),
    )
    print(f"omega-sbc listening on {args.host}:{args.port}", flush=True)
    try:
        await asyncio.Future()
    finally:
        transport.close()


def main() -> int:
    parser = argparse.ArgumentParser(prog="omega-sbc")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5060)
    parser.add_argument("--owned-cli", action="append", default=[])
    parser.add_argument("--dno", action="append", default=[])
    try:
        asyncio.run(_main(parser.parse_args()))
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
