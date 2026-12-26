import asyncio

import pytest

from app.ws_manager import WebSocketManager


class FakeWebSocket:
    def __init__(self):
        self.accepted = 0
        self.sent = []
        self.closed = []
        self.fail_send = False

    async def accept(self):
        self.accepted += 1

    async def send_json(self, payload):
        if self.fail_send:
            raise RuntimeError("transport failed")
        self.sent.append(payload)

    async def close(self, code=1000):
        self.closed.append(code)


class SlowWebSocket(FakeWebSocket):
    async def send_json(self, payload):
        await asyncio.sleep(0.1)
        self.sent.append(payload)


class ConcurrentSendGuardWebSocket(FakeWebSocket):
    def __init__(self):
        super().__init__()
        self.active_sends = 0
        self.overlap_detected = False

    async def send_json(self, payload):
        self.active_sends += 1
        if self.active_sends > 1:
            self.overlap_detected = True
        await asyncio.sleep(0.01)
        self.sent.append(payload)
        self.active_sends -= 1


@pytest.mark.asyncio
async def test_connect_and_disconnect_are_idempotent_and_cleanup_empty_tenant():
    manager = WebSocketManager()
    socket = FakeWebSocket()

    await manager.connect("tenant-a", socket)
    await manager.connect("tenant-a", socket)
    assert socket.accepted == 2

    await manager.disconnect("tenant-a", socket)
    await manager.disconnect("tenant-a", socket)

    assert "tenant-a" not in manager._connections
    assert socket not in manager._send_locks


@pytest.mark.asyncio
async def test_publish_isolated_between_tenants():
    manager = WebSocketManager()
    tenant_a = FakeWebSocket()
    tenant_b = FakeWebSocket()
    await manager.connect("tenant-a", tenant_a)
    await manager.connect("tenant-b", tenant_b)

    await manager.publish("tenant-a", {"type": "sms.status", "id": "message-a"})

    assert tenant_a.sent == [{"type": "sms.status", "id": "message-a"}]
    assert tenant_b.sent == []


@pytest.mark.asyncio
async def test_failed_client_is_removed_without_blocking_healthy_clients():
    manager = WebSocketManager()
    broken = FakeWebSocket()
    healthy = FakeWebSocket()
    broken.fail_send = True
    await manager.connect("tenant-a", broken)
    await manager.connect("tenant-a", healthy)

    await manager.publish("tenant-a", {"type": "sms.dlr", "status": "DELIVRD"})

    assert healthy.sent == [{"type": "sms.dlr", "status": "DELIVRD"}]
    assert broken not in manager._connections.get("tenant-a", set())
    assert broken.closed == [1011]


@pytest.mark.asyncio
async def test_slow_client_times_out_and_is_removed():
    manager = WebSocketManager(send_timeout_seconds=0.01)
    slow = SlowWebSocket()
    healthy = FakeWebSocket()
    await manager.connect("tenant-a", slow)
    await manager.connect("tenant-a", healthy)

    await manager.publish("tenant-a", {"type": "voice.status", "status": "ANSWERED"})

    assert healthy.sent == [{"type": "voice.status", "status": "ANSWERED"}]
    assert slow not in manager._connections.get("tenant-a", set())
    assert slow.closed == [1011]


@pytest.mark.asyncio
async def test_concurrent_publish_calls_are_serialized_per_socket():
    manager = WebSocketManager()
    socket = ConcurrentSendGuardWebSocket()
    await manager.connect("tenant-a", socket)

    await asyncio.gather(
        manager.publish("tenant-a", {"type": "event.one"}),
        manager.publish("tenant-a", {"type": "event.two"}),
    )

    assert socket.overlap_detected is False
    assert len(socket.sent) == 2


@pytest.mark.asyncio
async def test_broadcast_uses_event_data_envelope():
    manager = WebSocketManager()
    socket = FakeWebSocket()
    await manager.connect("tenant-a", socket)

    await manager.broadcast("tenant-a", "voice.answered", {"call_uuid": "call-1"})

    assert socket.sent == [{
        "event": "voice.answered",
        "data": {"call_uuid": "call-1"},
    }]


@pytest.mark.asyncio
async def test_empty_tenant_and_invalid_event_are_rejected():
    manager = WebSocketManager()
    socket = FakeWebSocket()

    with pytest.raises(ValueError):
        await manager.connect("", socket)
    with pytest.raises(ValueError):
        await manager.broadcast("tenant-a", "", {})
    with pytest.raises(TypeError):
        await manager.publish("tenant-a", "not-a-mapping")
