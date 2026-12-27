from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.gateway_cost_ledger import GatewayCostLedger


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


@pytest.mark.asyncio
async def test_ledger_manual_entry_returns_same_idempotent_entry():
    existing = {
        "id": "ledger-id",
        "entry_type": "SIM_SUBSCRIPTION",
        "direction": "COST",
        "amount_micropln": 25000000,
        "quantity": Decimal("1.000"),
        "unit": "month",
        "external_reference": "sim-1:2026-12",
        "occurred_at": None,
    }
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[
        FakeResult(None),
        FakeResult(existing),
    ])

    result = await GatewayCostLedger().record_manual_entry(
        db,
        tenant_id="tenant-id",
        entry_type="SIM_SUBSCRIPTION",
        direction="COST",
        amount_micropln=25000000,
        external_reference="sim-1:2026-12",
        quantity=1,
        unit="month",
    )

    assert result["id"] == "ledger-id"
    assert db.execute.await_count == 2


@pytest.mark.asyncio
async def test_ledger_rejects_conflicting_replay_for_same_reference():
    existing = {
        "id": "ledger-id",
        "entry_type": "SIM_SUBSCRIPTION",
        "direction": "COST",
        "amount_micropln": 25000000,
        "quantity": Decimal("1.000"),
        "unit": "month",
        "external_reference": "sim-1:2026-12",
        "occurred_at": None,
    }
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[
        FakeResult(None),
        FakeResult(existing),
    ])

    with pytest.raises(ValueError, match="different ledger values"):
        await GatewayCostLedger().record_manual_entry(
            db,
            tenant_id="tenant-id",
            entry_type="SIM_SUBSCRIPTION",
            direction="COST",
            amount_micropln=30000000,
            external_reference="sim-1:2026-12",
            quantity=1,
            unit="month",
        )


@pytest.mark.asyncio
async def test_ledger_does_not_allow_external_reference_owned_by_another_tenant():
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[
        FakeResult(None),
        FakeResult(None),
    ])

    with pytest.raises(ValueError, match="another tenant"):
        await GatewayCostLedger().record_manual_entry(
            db,
            tenant_id="tenant-b",
            entry_type="DEVICE_PURCHASE",
            direction="COST",
            amount_micropln=100000000,
            external_reference="serial-123-purchase",
        )
