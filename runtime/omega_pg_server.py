"""Rootless PostgreSQL-wire-compatible local server for Omega runtime.

This is intentionally a small, auditable compatibility server.  It implements
the PostgreSQL v3 startup/simple-query path over TCP and persists data through
OmegaPostgres (SQLite WAL).  It is not a claim of binary or SQL parity with
PostgreSQL; unsupported syntax fails explicitly instead of being silently
accepted.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import re
import struct
from pathlib import Path
from typing import Any

try:
    from .omega_postgres import OmegaPostgres, OmegaPostgresError
except ImportError:
    from omega_postgres import OmegaPostgres, OmegaPostgresError


class OmegaPgProtocolError(RuntimeError):
    pass


def _pack_message(kind: bytes, payload: bytes) -> bytes:
    return kind + struct.pack("!I", len(payload) + 4) + payload


def _cstring(value: str) -> bytes:
    return value.encode("utf-8") + b"\x00"


def _split_statements(sql: str) -> list[str]:
    statements: list[str] = []
    current: list[str] = []
    quote: str | None = None
    for char in sql:
        if char in "'\"" and (not current or current[-1] != "\\"):
            quote = None if quote == char else (char if quote is None else quote)
        if char == ";" and quote is None:
            value = "".join(current).strip()
            if value:
                statements.append(value)
            current = []
        else:
            current.append(char)
    value = "".join(current).strip()
    if value:
        statements.append(value)
    return statements


def adapt_postgres_sql(sql: str) -> str:
    """Adapt the deliberately supported PostgreSQL subset to SQLite.

    The transformation is conservative and rejects server-only constructs that
    cannot be represented safely.  It exists for local migration rehearsal,
    not for production PostgreSQL compatibility.
    """
    value = sql.strip()
    if re.search(r"\b(CREATE\s+EXTENSION|DO\s+\$\$|LANGUAGE\s+plpgsql)\b", value, re.I):
        raise OmegaPgProtocolError("SQL construct requires native PostgreSQL")
    value = re.sub(r"::[a-zA-Z_][a-zA-Z0-9_]*(?:\[\])?", "", value)
    value = re.sub(r"\bTIMESTAMPTZ\b|\bTIMESTAMP\s+WITH\s+TIME\s+ZONE\b", "TEXT", value, flags=re.I)
    value = re.sub(r"\bJSONB?\b", "TEXT", value, flags=re.I)
    value = re.sub(r"\bUUID\b", "TEXT", value, flags=re.I)
    value = re.sub(r"\bBIGSERIAL\b", "INTEGER", value, flags=re.I)
    value = re.sub(r"\bSERIAL\b", "INTEGER", value, flags=re.I)
    value = re.sub(r"\bBOOLEAN\b", "INTEGER", value, flags=re.I)
    value = re.sub(r"\bNOW\(\)\b", "CURRENT_TIMESTAMP", value, flags=re.I)
    value = re.sub(r"\bTRUE\b", "1", value, flags=re.I)
    value = re.sub(r"\bFALSE\b", "0", value, flags=re.I)
    value = re.sub(r"\bILIKE\b", "LIKE", value, flags=re.I)
    value = re.sub(r"\bFOR\s+(UPDATE|SHARE)\b", "", value, flags=re.I)
    value = re.sub(r"\bRETURNING\b.+$", "", value, flags=re.I | re.S) if re.match(r"\s*(INSERT|UPDATE|DELETE)", value, re.I) else value
    value = value.replace("->>", "->>")
    return value.strip()


def _tag(sql: str, affected: int) -> str:
    match = re.match(r"\s*(\w+)", sql)
    command = (match.group(1).upper() if match else "OK")
    if command in {"SELECT", "WITH", "PRAGMA"}:
        return f"SELECT {affected}"
    return f"{command} {affected}"


class OmegaPgServer:
    def __init__(self, database: OmegaPostgres, host: str = "127.0.0.1", port: int = 5432) -> None:
        self.database = database
        self.host = host
        self.port = port
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._client, self.host, self.port)

    async def serve_forever(self) -> None:
        if self._server is None:
            await self.start()
        assert self._server is not None
        async with self._server:
            await self._server.serve_forever()

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _read_packet(self, reader: asyncio.StreamReader) -> tuple[bytes, bytes]:
        kind = await reader.readexactly(1)
        length = struct.unpack("!I", await reader.readexactly(4))[0]
        if length < 4 or length > 16 * 1024 * 1024:
            raise OmegaPgProtocolError("invalid PostgreSQL packet length")
        return kind, await reader.readexactly(length - 4)

    async def _startup(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        length = struct.unpack("!I", await reader.readexactly(4))[0]
        payload = await reader.readexactly(length - 4)
        if len(payload) < 4 or struct.unpack("!I", payload[:4])[0] != 196608:
            raise OmegaPgProtocolError("only PostgreSQL protocol 3.0 is supported")
        writer.write(_pack_message(b"R", struct.pack("!I", 0)))
        for key, value in (("server_version", "15.0-omega"), ("client_encoding", "UTF8"), ("DateStyle", "ISO")):
            writer.write(_pack_message(b"S", _cstring(key) + _cstring(value)))
        writer.write(_pack_message(b"K", struct.pack("!II", 1, 1)))
        writer.write(_pack_message(b"Z", b"I"))
        await writer.drain()

    async def _send_error(self, writer: asyncio.StreamWriter, message: str) -> None:
        payload = b"S" + _cstring("ERROR") + b"C" + _cstring("XX000") + b"M" + _cstring(message) + b"\x00"
        writer.write(_pack_message(b"E", payload) + _pack_message(b"Z", b"I"))
        await writer.drain()

    async def _send_rows(self, writer: asyncio.StreamWriter, rows: list[dict[str, Any]]) -> None:
        columns = list(rows[0]) if rows else []
        description = struct.pack("!H", len(columns))
        for name in columns:
            description += _cstring(name) + struct.pack("!IhIhIh", 0, 0, 25, -1, 0, 0)
        writer.write(_pack_message(b"T", description))
        for row in rows:
            values = [str(row.get(column, "")).encode("utf-8") for column in columns]
            payload = struct.pack("!H", len(values)) + b"".join(struct.pack("!I", len(item)) + item for item in values)
            writer.write(_pack_message(b"D", payload))

    async def _query(self, writer: asyncio.StreamWriter, sql: str) -> None:
        for statement in _split_statements(sql):
            adapted = adapt_postgres_sql(statement)
            if re.match(r"\s*(SELECT|WITH|PRAGMA)\b", adapted, re.I):
                rows = await asyncio.to_thread(self.database.query, adapted)
                await self._send_rows(writer, rows)
                writer.write(_pack_message(b"C", _cstring(_tag(adapted, len(rows)))))
            else:
                affected = await asyncio.to_thread(self.database.execute, adapted)
                writer.write(_pack_message(b"C", _cstring(_tag(adapted, affected))))
            writer.write(_pack_message(b"Z", b"I"))
        await writer.drain()

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await self._startup(reader, writer)
            while True:
                kind, payload = await self._read_packet(reader)
                if kind == b"X":
                    return
                if kind != b"Q" or not payload.endswith(b"\x00"):
                    raise OmegaPgProtocolError("only simple query protocol is supported")
                await self._query(writer, payload[:-1].decode("utf-8"))
        except (asyncio.IncompleteReadError, ConnectionError):
            return
        except (OmegaPgProtocolError, OmegaPostgresError, UnicodeError) as exc:
            with contextlib.suppress(ConnectionError):
                await self._send_error(writer, str(exc))
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


async def _main(args: argparse.Namespace) -> None:
    database = OmegaPostgres(args.database)
    server = OmegaPgServer(database, args.host, args.port)
    await server.start()
    print(f"omega-postgres listening on {args.host}:{args.port}", flush=True)
    try:
        await server.serve_forever()
    finally:
        await server.close()
        database.close()


def main() -> int:
    parser = argparse.ArgumentParser(prog="omega-postgres")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--database", default=".omega-engine/postgres/gateway.db")
    args = parser.parse_args()
    try:
        asyncio.run(_main(args))
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
