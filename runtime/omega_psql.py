"""Small psql-compatible client for the Omega PostgreSQL wire server."""

from __future__ import annotations

import argparse
import socket
import struct
from pathlib import Path


def _cstring(value: str) -> bytes:
    return value.encode() + b"\x00"


def _packet(kind: bytes, payload: bytes) -> bytes:
    return kind + struct.pack("!I", len(payload) + 4) + payload


def _startup(user: str, database: str) -> bytes:
    payload = struct.pack("!I", 196608) + _cstring("user") + _cstring(user) + _cstring("database") + _cstring(database) + b"\x00"
    return struct.pack("!I", len(payload) + 4) + payload


def _read(sock: socket.socket) -> tuple[bytes, bytes]:
    kind = sock.recv(1)
    if not kind:
        raise ConnectionError("server closed connection")
    header = sock.recv(4)
    length = struct.unpack("!I", header)[0]
    payload = b""
    while len(payload) < length - 4:
        chunk = sock.recv(length - 4 - len(payload))
        if not chunk:
            raise ConnectionError("server closed packet")
        payload += chunk
    return kind, payload


def query(host: str, port: int, user: str, database: str, sql: str) -> str:
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.sendall(_startup(user, database))
        while True:
            kind, _ = _read(sock)
            if kind == b"Z":
                break
        sock.sendall(_packet(b"Q", _cstring(sql)))
        columns: list[str] = []
        output: list[str] = []
        while True:
            kind, payload = _read(sock)
            if kind == b"T":
                count = struct.unpack("!H", payload[:2])[0]
                cursor = 2
                columns = []
                for _ in range(count):
                    end = payload.index(b"\x00", cursor)
                    columns.append(payload[cursor:end].decode())
                    cursor = end + 19
            elif kind == b"D":
                count = struct.unpack("!H", payload[:2])[0]
                cursor = 2
                values: list[str] = []
                for _ in range(count):
                    size = struct.unpack("!I", payload[cursor:cursor + 4])[0]
                    cursor += 4
                    values.append(payload[cursor:cursor + size].decode())
                    cursor += size
                output.append("\t".join(values))
            elif kind == b"C":
                output.append(payload.rstrip(b"\x00").decode())
            elif kind == b"E":
                raise RuntimeError(payload.decode(errors="replace"))
            elif kind == b"Z":
                break
        if columns:
            output.insert(0, "\t".join(columns))
        return "\n".join(output)


def main() -> int:
    parser = argparse.ArgumentParser(prog="omega-psql", add_help=False)
    parser.add_argument("--help", action="help")
    parser.add_argument("-h", "--host", default="127.0.0.1")
    parser.add_argument("-p", "--port", type=int, default=5432)
    parser.add_argument("-U", "--username", default="omega")
    parser.add_argument("-d", "--dbname", default="gateway")
    parser.add_argument("-c", "--command")
    parser.add_argument("-f", "--file", type=Path)
    args = parser.parse_args()
    sql = args.command
    if args.file:
        sql = args.file.read_text(encoding="utf-8")
    if not sql:
        raise SystemExit("omega-psql requires -c or -f")
    print(query(args.host, args.port, args.username, args.dbname, sql))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
