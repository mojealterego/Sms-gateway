"""Minimal deterministic in-process PostgreSQL/RabbitMQ equivalents for tests.

These are not production databases or brokers. They reproduce the invariants
needed by the SMS harness: atomic claim, lease fencing, ack/nack, requeue and
DLQ. This removes Docker as a prerequisite for unit/contract verification while
keeping real PostgreSQL/RabbitMQ E2E as a separate gate.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any


@dataclass
class LocalJob:
    job_id: str
    payload: dict[str, Any]
    status: str = "PENDING"
    attempts: int = 0
    lease_owner: str | None = None
    lease_until: float = 0.0


class InProcessPostgres:
    def __init__(self) -> None:
        self.jobs: dict[str, LocalJob] = {}
        self._lock = asyncio.Lock()

    async def insert_job(self, job_id: str, payload: dict[str, Any]) -> None:
        async with self._lock:
            if job_id in self.jobs:
                raise ValueError("duplicate job")
            self.jobs[job_id] = LocalJob(job_id=job_id, payload=dict(payload))

    async def claim(self, job_id: str, worker: str, *, lease_seconds: float = 30.0) -> bool:
        now = time.monotonic()
        async with self._lock:
            job = self.jobs[job_id]
            if job.status == "DONE":
                return False
            if job.status == "CLAIMED" and job.lease_until > now:
                return False
            job.status = "CLAIMED"
            job.attempts += 1
            job.lease_owner = worker
            job.lease_until = now + lease_seconds
            return True

    async def complete(self, job_id: str, worker: str) -> bool:
        async with self._lock:
            job = self.jobs[job_id]
            if job.status != "CLAIMED" or job.lease_owner != worker:
                return False
            job.status = "DONE"
            job.lease_until = 0.0
            return True


class InProcessRabbitMQ:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.dlq: list[dict[str, Any]] = []

    async def publish(self, envelope: dict[str, Any]) -> None:
        await self.queue.put(dict(envelope))

    async def consume(self) -> dict[str, Any]:
        return await self.queue.get()

    async def ack(self, envelope: dict[str, Any]) -> None:
        self.queue.task_done()

    async def nack(self, envelope: dict[str, Any], *, requeue: bool) -> None:
        self.queue.task_done()
        if requeue:
            await self.queue.put(dict(envelope))
        else:
            self.dlq.append(dict(envelope))


class LocalSmsIntegrationHarness:
    def __init__(self) -> None:
        self.db = InProcessPostgres()
        self.broker = InProcessRabbitMQ()
        self.submissions: list[str] = []

    async def submit_once(self, job_id: str, worker: str) -> bool:
        envelope = await self.broker.consume()
        if envelope.get("job_id") != job_id:
            await self.broker.nack(envelope, requeue=False)
            return False
        if not await self.db.claim(job_id, worker):
            await self.broker.ack(envelope)
            return False
        self.submissions.append(job_id)
        await self.db.complete(job_id, worker)
        await self.broker.ack(envelope)
        return True
