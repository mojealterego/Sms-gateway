from unittest.mock import AsyncMock

import pytest

from app.sim_number_pool import SimNumberPool


class FakeMappings:
    def __init__(self, row):
        self.row = row

    def first(self):
        return self.row


class FakeResult:
    def __init__(self, row):
        self.row = row

    def mappings(self):
        return FakeMappings(self.row)

    def scalar_one_or_none(self):
        if isinstance(self.row, dict):
            return self.row.get("id")
        return self.row


@pytest.mark.asyncio
async def test_sim_reservation_is_atomic_and_returns_the_selected_slot():
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[
        FakeResult({"gateway_device_id": "device-id"}),
        FakeResult("device-id"),
        FakeResult({"id": "sim-id"}),
        FakeResult({"id": "number-id"}),
        FakeResult({
            "id": "sim-id",
            "gateway_device_id": "device-id",
            "sim_number": 2,
            "phone_number": "+48500100200",
            "daily_sms_cap": 500,
            "daily_sms_sent": 12,
            "sms_cost_micropln": 300,
            "monthly_cost_micropln": 20000000,
        }),
    ])

    result = await SimNumberPool().reserve_capacity(
        db,
        tenant_id="tenant-id",
        gateway_sim_id="sim-id",
        parts_count=3,
    )

    assert result["sim_number"] == 2
    assert result["daily_sms_sent"] == 12
    sql = str(db.execute.call_args.args[0])
    assert "UPDATE gateway_sims" in sql
    assert "d.status='ONLINE'" in sql
    assert "s.daily_sms_cap" in sql
    assert "n.verified_at IS NOT NULL" in sql
    assert "n.capabilities->>'sms_mt'='true'" in sql
    assert db.execute.await_count == 5


@pytest.mark.asyncio
async def test_sim_reservation_fails_when_device_or_sim_is_not_eligible():
    db = AsyncMock()
    db.execute = AsyncMock(return_value=FakeResult(None))

    with pytest.raises(LookupError, match="offline"):
        await SimNumberPool().reserve_capacity(
            db,
            tenant_id="tenant-id",
            gateway_sim_id="sim-id",
            number_id="number-id",
            source_e164="+48500100200",
            parts_count=1,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("parts", [0, -1, 11])
async def test_sim_reservation_rejects_invalid_segment_count(parts):
    db = AsyncMock()
    with pytest.raises(ValueError):
        await SimNumberPool().reserve_capacity(
            db,
            tenant_id="tenant-id",
            gateway_sim_id="sim-id",
            parts_count=parts,
        )
    db.execute.assert_not_called()


@pytest.mark.asyncio
async def test_release_capacity_refunds_only_same_day_reservations():
    db = AsyncMock()
    db.execute = AsyncMock()

    await SimNumberPool().release_capacity(
        db,
        tenant_id="tenant-id",
        gateway_sim_id="sim-id",
        parts_count=3,
    )

    sql = str(db.execute.call_args.args[0])
    assert "GREATEST(0,daily_sms_sent-:parts)" in sql
    assert "last_reset_date=CURRENT_DATE" in sql
    assert db.execute.call_args.kwargs == {}


@pytest.mark.asyncio
async def test_release_capacity_rejects_invalid_segment_count():
    db = AsyncMock()
    with pytest.raises(ValueError):
        await SimNumberPool().release_capacity(
            db,
            tenant_id="tenant-id",
            gateway_sim_id="sim-id",
            parts_count=11,
        )
    db.execute.assert_not_called()
