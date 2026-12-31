"""Omega RabbitMQ equivalent: durable local exchanges, queues, ACK/NACK and DLQ."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any


class OmegaBrokerError(RuntimeError):
    pass


class OmegaRabbitMQ:
    def __init__(self, path: str | Path = ".omega-engine/rabbitmq/broker.db") -> None:
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, timeout=30.0, isolation_level=None, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=FULL")
        self.connection.execute("PRAGMA busy_timeout=30000")
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self.connection.executescript(
            """CREATE TABLE IF NOT EXISTS exchanges(name TEXT PRIMARY KEY, kind TEXT NOT NULL);
               CREATE TABLE IF NOT EXISTS queues(name TEXT PRIMARY KEY, durable INTEGER NOT NULL, dlq TEXT);
               CREATE TABLE IF NOT EXISTS bindings(exchange TEXT NOT NULL, queue TEXT NOT NULL, pattern TEXT NOT NULL,
                   PRIMARY KEY(exchange, queue, pattern));
               CREATE TABLE IF NOT EXISTS messages(
                   id TEXT PRIMARY KEY, queue TEXT NOT NULL, body BLOB NOT NULL, headers TEXT NOT NULL,
                   status TEXT NOT NULL DEFAULT 'READY', consumer TEXT, delivery_tag INTEGER,
                   attempts INTEGER NOT NULL DEFAULT 0, visible_at REAL NOT NULL, created_at REAL NOT NULL);
               CREATE INDEX IF NOT EXISTS messages_ready_idx ON messages(queue, status, visible_at, id);"""
        )
        self.declare_exchange("amq.direct")
        self.declare_queue("sms.outbound", durable=True, dlq="sms.outbound.dlq")
        self.declare_queue("sms.outbound.dlq", durable=True)

    def declare_exchange(self, name: str, kind: str = "direct") -> None:
        if not name or "/" in name:
            raise OmegaBrokerError("invalid exchange")
        with self._lock:
            self.connection.execute("INSERT OR IGNORE INTO exchanges(name, kind) VALUES(?, ?)", (name, kind))

    def declare_queue(self, name: str, *, durable: bool = True, dlq: str | None = None) -> None:
        if not name or "/" in name:
            raise OmegaBrokerError("invalid queue")
        with self._lock:
            self.connection.execute("INSERT OR IGNORE INTO queues(name, durable, dlq) VALUES(?, ?, ?)", (name, int(durable), dlq))
            if dlq:
                self.connection.execute("INSERT OR IGNORE INTO queues(name, durable) VALUES(?, 1)", (dlq,))

    def bind(self, exchange: str, queue: str, pattern: str) -> None:
        with self._lock:
            self.connection.execute("INSERT OR IGNORE INTO bindings(exchange, queue, pattern) VALUES(?, ?, ?)", (exchange, queue, pattern))

    def publish(self, exchange: str, routing_key: str, body: bytes | dict[str, Any], *, headers: dict[str, Any] | None = None) -> int:
        payload = body if isinstance(body, bytes) else json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        with self._condition:
            targets = self.connection.execute(
                "SELECT queue, pattern FROM bindings WHERE exchange=? AND (pattern=? OR pattern='#')",
                (exchange, routing_key),
            ).fetchall()
            if not targets and exchange == "amq.direct":
                targets = self.connection.execute("SELECT name, name FROM queues WHERE name=?", (routing_key,)).fetchall()
            if not targets:
                raise OmegaBrokerError(f"unroutable message: {routing_key}")
            tag = int(time.time_ns())
            for row in targets:
                message_id = str(uuid.uuid4())
                self.connection.execute(
                    "INSERT INTO messages(id, queue, body, headers, delivery_tag, visible_at, created_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                    (message_id, row[0], payload, json.dumps(headers or {}, sort_keys=True), tag, time.monotonic(), time.time()),
                )
            self._condition.notify_all()
            return tag

    def get(self, queue: str, consumer: str, *, timeout: float = 5.0, visibility_timeout: float = 30.0) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout
        with self._condition:
            while True:
                now = time.monotonic()
                row = self.connection.execute(
                    """SELECT * FROM messages WHERE queue=? AND
                       ((status='READY' AND visible_at<=?) OR (status='IN_FLIGHT' AND visible_at<=?))
                       ORDER BY created_at, id LIMIT 1""",
                    (queue, now, now),
                ).fetchone()
                if row is not None:
                    self.connection.execute(
                        "UPDATE messages SET status='IN_FLIGHT', consumer=?, attempts=attempts+1, visible_at=? WHERE id=?",
                        (consumer, now + visibility_timeout, row["id"]),
                    )
                    result = dict(row)
                    result["body"] = bytes(result["body"])
                    result["headers"] = json.loads(result["headers"])
                    result["attempts"] = int(result["attempts"]) + 1
                    return result
                remaining = deadline - now
                if remaining <= 0:
                    return None
                self._condition.wait(timeout=remaining)

    def ack(self, message_id: str, consumer: str) -> None:
        with self._condition:
            changed = self.connection.execute(
                "DELETE FROM messages WHERE id=? AND status='IN_FLIGHT' AND consumer=?", (message_id, consumer)
            ).rowcount
            if changed != 1:
                raise OmegaBrokerError("ack fencing failed")
            self._condition.notify_all()

    def nack(self, message_id: str, consumer: str, *, requeue: bool) -> None:
        with self._condition:
            row = self.connection.execute("SELECT queue, id FROM messages WHERE id=? AND consumer=?", (message_id, consumer)).fetchone()
            if row is None:
                raise OmegaBrokerError("nack fencing failed")
            if requeue:
                self.connection.execute("UPDATE messages SET status='READY', consumer=NULL, visible_at=? WHERE id=?", (time.monotonic(), message_id))
            else:
                dlq = self.connection.execute("SELECT dlq FROM queues WHERE name=?", (row["queue"],)).fetchone()
                if dlq and dlq[0]:
                    self.connection.execute("UPDATE messages SET queue=?, status='READY', consumer=NULL, visible_at=? WHERE id=?", (dlq[0], time.monotonic(), message_id))
                else:
                    self.connection.execute("DELETE FROM messages WHERE id=?", (message_id,))
            self._condition.notify_all()

    def health(self) -> dict[str, Any]:
        row = self.connection.execute("PRAGMA quick_check").fetchone()
        return {"status": "ok" if row and row[0] == "ok" else "failed", "path": str(self.path), "queues": self.connection.execute("SELECT COUNT(*) FROM queues").fetchone()[0]}

    def close(self) -> None:
        self.connection.close()


class AsyncOmegaRabbitMQ:
    def __init__(self, path: str | Path = ".omega-engine/rabbitmq/broker.db") -> None:
        self.path = path
        self._broker: OmegaRabbitMQ | None = None

    async def open(self) -> "AsyncOmegaRabbitMQ":
        self._broker = await asyncio.to_thread(OmegaRabbitMQ, self.path)
        return self

    @property
    def broker(self) -> OmegaRabbitMQ:
        if self._broker is None:
            raise OmegaBrokerError("broker is not open")
        return self._broker

    async def close(self) -> None:
        if self._broker is not None:
            await asyncio.to_thread(self.broker.close)
            self._broker = None
