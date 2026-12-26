"""Tenant-scoped, bounded and concurrency-safe WebSocket delivery."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Mapping

from fastapi import WebSocket

logger = logging.getLogger(__name__)

DEFAULT_SEND_TIMEOUT_SECONDS = 5.0
CLOSE_TIMEOUT_SECONDS = 0.5


class WebSocketManager:
    """Manage tenant-isolated WebSocket connections and event delivery.

    The registry lock is never held while performing network I/O. Each socket
    has its own send lock so concurrent publishers cannot interleave frames.
    A slow or broken client is removed without blocking delivery to other
    clients for longer than the configured send timeout.
    """

    def __init__(self, send_timeout_seconds: float = DEFAULT_SEND_TIMEOUT_SECONDS) -> None:
        if send_timeout_seconds <= 0:
            raise ValueError("send_timeout_seconds must be greater than zero")
        self._connections: dict[str, set[WebSocket]] = {}
        self._send_locks: dict[WebSocket, asyncio.Lock] = {}
        self._lock = asyncio.Lock()
        self._send_timeout_seconds = send_timeout_seconds

    @staticmethod
    def _validate_tenant(tenant_id: str) -> None:
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ValueError("tenant_id must be a non-empty string")

    async def connect(self, tenant_id: str, websocket: WebSocket) -> None:
        self._validate_tenant(tenant_id)
        await websocket.accept()
        async with self._lock:
            self._connections.setdefault(tenant_id, set()).add(websocket)
            self._send_locks.setdefault(websocket, asyncio.Lock())

    async def disconnect(self, tenant_id: str, websocket: WebSocket) -> None:
        self._validate_tenant(tenant_id)
        async with self._lock:
            sockets = self._connections.get(tenant_id)
            if sockets is not None:
                sockets.discard(websocket)
                if not sockets:
                    self._connections.pop(tenant_id, None)

            # Remove a send lock only after the socket has been detached from
            # every tenant bucket. Normally a socket belongs to one tenant.
            if not any(websocket in active for active in self._connections.values()):
                self._send_locks.pop(websocket, None)

    async def _send_one(
        self,
        tenant_id: str,
        websocket: WebSocket,
        send_lock: asyncio.Lock,
        event: Mapping[str, Any],
    ) -> None:
        try:
            async def serialized_send() -> None:
                async with send_lock:
                    await websocket.send_json(dict(event))

            await asyncio.wait_for(
                serialized_send(),
                timeout=self._send_timeout_seconds,
            )
        except Exception as exc:
            # Do not log event payloads: they may contain SMS message content,
            # telephone numbers or other tenant data.
            logger.warning(
                "websocket_delivery_failed tenant_id=%s error_type=%s",
                tenant_id,
                type(exc).__name__,
            )
            await self.disconnect(tenant_id, websocket)
            try:
                await asyncio.wait_for(
                    websocket.close(code=1011),
                    timeout=CLOSE_TIMEOUT_SECONDS,
                )
            except Exception:
                # The peer may already have disconnected or the transport may
                # no longer be writable. Registry cleanup has already happened.
                pass

    async def publish(self, tenant_id: str, event: Mapping[str, Any]) -> None:
        """Publish an existing event envelope without changing its schema."""
        self._validate_tenant(tenant_id)
        if not isinstance(event, Mapping):
            raise TypeError("event must be a mapping")

        async with self._lock:
            sockets = tuple(
                (websocket, self._send_locks[websocket])
                for websocket in self._connections.get(tenant_id, set())
                if websocket in self._send_locks
            )

        if not sockets:
            return

        await asyncio.gather(
            *(
                self._send_one(tenant_id, websocket, send_lock, event)
                for websocket, send_lock in sockets
            )
        )

    async def broadcast(
        self,
        tenant_id: str,
        event_type: str,
        data: Mapping[str, Any],
    ) -> None:
        """Compatibility API for event/data envelopes."""
        if not isinstance(event_type, str) or not event_type.strip():
            raise ValueError("event_type must be a non-empty string")
        if not isinstance(data, Mapping):
            raise TypeError("data must be a mapping")
        await self.publish(
            tenant_id,
            {"event": event_type, "data": dict(data)},
        )


ws_manager = WebSocketManager()
