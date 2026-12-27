import pytest

from app import gateway_health_monitor as monitor

DEVICE_ID = "00000000-0000-4000-8000-000000000001"
TENANT_ID = "00000000-0000-4000-8000-000000000002"


class FakeResult:
    def __init__(self, rows=()):
        self._rows = list(rows)

    def mappings(self):
        return self

    def all(self):
        return self._rows


class FakeDatabase:
    def __init__(self):
        self.executions = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    def begin(self):
        return self

    async def execute(self, statement, params=None):
        sql = str(statement)
        self.executions.append((sql, params or {}))
        if "SELECT id,tenant_id,status" in sql:
            return FakeResult([{
                "id": DEVICE_ID,
                "tenant_id": TENANT_ID,
                "status": "PENDING",
            }])
        return FakeResult()

    async def rollback(self):
        return None


@pytest.mark.asyncio
async def test_credentials_failure_still_persists_offline_status(monkeypatch):
    db = FakeDatabase()

    class FailingRegistry:
        async def get_credentials(self, *args, **kwargs):
            raise RuntimeError("credential decryption failed")

        async def sync_sim_cards(self, *args, **kwargs):
            raise AssertionError("SIM sync must not run after credential failure")

    published = []

    async def publish(tenant_id, event):
        published.append((tenant_id, event))

    monkeypatch.setattr(monitor, "SessionLocal", lambda: db)
    monkeypatch.setattr(monitor, "gateway_device_registry", FailingRegistry())
    monkeypatch.setattr(monitor.ws_manager, "publish", publish)

    result = await monitor.monitor_gateway_devices_once()

    assert result == {"checked": 1, "online": 0, "offline": 1}
    device_update = next(
        (sql, params) for sql, params in db.executions
        if "UPDATE gateway_devices" in sql
    )
    sql, params = device_update
    assert params["status"] == "OFFLINE"
    assert params["healthy"] is False
    assert params["reachable"] is False
    assert "last_seen_at=CASE WHEN :reachable THEN now()" in sql
    assert "last_health_ok_at=CASE WHEN :healthy THEN now()" in sql
    assert published == [(
        TENANT_ID,
        {
            "type": "gateway.device_status",
            "device_id": DEVICE_ID,
            "status": "OFFLINE",
            "error_code": "ANDROID_HEALTH_CHECK_FAILED",
        },
    )]
