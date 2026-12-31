"""Omega PostgreSQL equivalent: durable transactional SQL store without a server.

It uses SQLite WAL as the local storage engine and exposes the invariants needed
by Sms-gateway: migrations, transactions, busy-timeout, backups and health.
The API deliberately does not pretend to be PostgreSQL wire-compatible.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator, Sequence


class OmegaPostgresError(RuntimeError):
    pass


class OmegaPostgres:
    def __init__(self, path: str | Path = ".omega-engine/postgres/gateway.db") -> None:
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(
            self.path,
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=FULL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=30000")
        self._migrate()

    def _migrate(self) -> None:
        with self.transaction() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS omega_migrations (version INTEGER PRIMARY KEY, applied_at INTEGER NOT NULL)"
            )
            version = int(connection.execute("SELECT COALESCE(MAX(version), 0) FROM omega_migrations").fetchone()[0])
            if version < 1:
                connection.execute(
                    """CREATE TABLE omega_outbox (
                        id TEXT PRIMARY KEY,
                        routing_key TEXT NOT NULL,
                        payload TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'PENDING',
                        attempts INTEGER NOT NULL DEFAULT 0,
                        lease_owner TEXT,
                        lease_until REAL NOT NULL DEFAULT 0,
                        created_at INTEGER NOT NULL
                    )"""
                )
                connection.execute("CREATE INDEX omega_outbox_status_idx ON omega_outbox(status, lease_until)")
                connection.execute("INSERT INTO omega_migrations(version, applied_at) VALUES(1, ?)", (int(time.time()),))

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            yield self.connection
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def execute(self, sql: str, parameters: Sequence[Any] = ()) -> int:
        try:
            with self.transaction() as connection:
                return int(connection.execute(sql, tuple(parameters)).rowcount)
        except sqlite3.Error as exc:
            raise OmegaPostgresError(str(exc)) from exc

    def query(self, sql: str, parameters: Sequence[Any] = ()) -> list[dict[str, Any]]:
        try:
            rows = self.connection.execute(sql, tuple(parameters)).fetchall()
            return [dict(row) for row in rows]
        except sqlite3.Error as exc:
            raise OmegaPostgresError(str(exc)) from exc

    def enqueue_outbox(self, message_id: str, routing_key: str, payload: dict[str, Any]) -> None:
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO omega_outbox(id, routing_key, payload, created_at) VALUES(?, ?, ?, ?)",
                (message_id, routing_key, json.dumps(payload, sort_keys=True), int(time.time())),
            )

    def claim_outbox(self, message_id: str, worker: str, *, lease_seconds: float = 30.0) -> dict[str, Any] | None:
        now = time.monotonic()
        with self.transaction() as connection:
            row = connection.execute(
                """SELECT * FROM omega_outbox
                   WHERE id = ? AND status != 'DONE'
                   AND (status = 'PENDING' OR lease_until <= ?)""",
                (message_id, now),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """UPDATE omega_outbox SET status='CLAIMED', attempts=attempts+1,
                   lease_owner=?, lease_until=? WHERE id=?""",
                (worker, now + lease_seconds, message_id),
            )
            result = dict(row)
            result["attempts"] = int(result["attempts"]) + 1
            result["payload"] = json.loads(result["payload"])
            return result

    def complete_outbox(self, message_id: str, worker: str) -> bool:
        with self.transaction() as connection:
            changed = connection.execute(
                "UPDATE omega_outbox SET status='DONE', lease_until=0 WHERE id=? AND status='CLAIMED' AND lease_owner=?",
                (message_id, worker),
            ).rowcount
            return changed == 1

    def backup(self, destination: str | Path) -> Path:
        target = Path(destination).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        backup_connection = sqlite3.connect(target)
        try:
            with backup_connection:
                self.connection.backup(backup_connection)
        finally:
            backup_connection.close()
        return target

    def health(self) -> dict[str, Any]:
        row = self.connection.execute("PRAGMA quick_check").fetchone()
        return {"status": "ok" if row and row[0] == "ok" else "failed", "path": str(self.path), "journal_mode": "wal"}

    def close(self) -> None:
        self.connection.close()


class AsyncOmegaPostgres:
    def __init__(self, path: str | Path = ".omega-engine/postgres/gateway.db") -> None:
        self.path = path
        self._database: OmegaPostgres | None = None

    async def open(self) -> "AsyncOmegaPostgres":
        self._database = await asyncio.to_thread(OmegaPostgres, self.path)
        return self

    @property
    def database(self) -> OmegaPostgres:
        if self._database is None:
            raise OmegaPostgresError("database is not open")
        return self._database

    async def health(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.database.health)

    async def close(self) -> None:
        if self._database is not None:
            await asyncio.to_thread(self.database.close)
            self._database = None
