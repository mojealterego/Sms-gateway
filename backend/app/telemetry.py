"""Bounded telemetry pipeline with deterministic loss accounting."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TelemetryEvent:
    kind: str
    payload: dict[str, Any]
    timestamp_ns: int


class TelemetryRing:
    def __init__(self, capacity: int = 4096) -> None:
        if capacity < 1:
            raise ValueError("capacity must be positive")
        self._events: deque[TelemetryEvent] = deque(maxlen=capacity)
        self._capacity = capacity
        self._lock = threading.Lock()
        self._accepted = 0
        self._overwritten = 0

    def push(self, kind: str, payload: dict[str, Any]) -> None:
        if not kind or not isinstance(payload, dict):
            raise ValueError("kind and payload are required")
        with self._lock:
            if len(self._events) == self._capacity:
                self._overwritten += 1
            self._events.append(TelemetryEvent(kind, dict(payload), time.time_ns()))
            self._accepted += 1

    def drain(self, limit: int = 256) -> list[TelemetryEvent]:
        if limit < 1:
            raise ValueError("limit must be positive")
        with self._lock:
            result = [self._events.popleft() for _ in range(min(limit, len(self._events)))]
        return result

    def metrics(self) -> dict[str, int]:
        with self._lock:
            return {"capacity": self._capacity, "queued": len(self._events), "accepted": self._accepted, "overwritten": self._overwritten}
