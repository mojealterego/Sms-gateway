from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException

from app.number_pool import (
    rotate_pool_number,
    select_sender,
    verify_clip_ownership,
)
from app.schemas import PoolStrategy


class FakeMappings:
    def __init__(self, rows):
        self.rows = rows

    def first(self):
        return self.rows[0] if self.rows else None

    def all(self):
        return self.rows


class FakeResult:
    def __init__(self, rows=None, scalar=None, returned=None):
        self.rows = list(rows or [])
        self.scalar = scalar
        self.returned = list(returned or [])

    def mappings(self):
        return FakeMappings(self.rows)

    def scalar_one_or_none(self):
        return self.scalar

    def fetchall(self):
        return self.returned


class FakeSession:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    async def execute(self, statement, params=None):
        sql = str(statement)
        self.calls.append((sql, params or {}))
        if not self.results:
            return FakeResult()
        return self.results.pop(0)


def number_row(number_id="f4f4f4f4-1111-4111-8111-111111111111"):
    return {
        "id": UUID(number_id),
        "e164_number": "+48500100200",
        "carrier_id": "carrier-a",
        "dlr_health_pct": 99,
        "daily_sms_cap": 2000,
        "daily_sms_sent": 0,
        "last_reset_date": "2026-12-26",
        "verified_at": "2026-01-01T00:00:00Z",
        "capabilities": {"sms_mt": True},
        "status": "ACTIVE",
    }


@pytest.mark.asyncio
async def test_sticky_sender_reuses_only_eligible_verified_number():
    row = number_row()
    session = FakeSession([
        FakeResult(),  # shared tenant-pool lock
        FakeResult(),  # tenant-recipient lock
        FakeResult(rows=[row]),  # eligible sticky mapping
        FakeResult(rows=[{"daily_sms_sent": 2, "last_reset_date": "2026-12-26"}]),  # segment quota reservation
        FakeResult(),  # activity timestamp update
    ])

    selected = await select_sender(
        session,
        "00000000-0000-4000-8000-000000000001",
        "+48500100201",
        PoolStrategy.sticky,
    )

    assert selected["id"] == row["id"]
    assert selected["daily_sms_sent"] == 2
    assert "verified_at IS NOT NULL" in session.calls[2][0]
    assert "FOR UPDATE OF r, n" in session.calls[2][0]
    assert "capabilities @>" in session.calls[2][0]
    assert "daily_sms_sent = CASE" in session.calls[3][0]


@pytest.mark.asyncio
async def test_round_robin_fallback_locks_candidate_and_persists_sticky_route():
    row = number_row()
    session = FakeSession([
        FakeResult(),  # shared pool lock
        FakeResult(),  # recipient lock
        FakeResult(rows=[row]),  # selected candidate
        FakeResult(rows=[{"daily_sms_sent": 3, "last_reset_date": "2026-12-26"}]),  # segment quota reservation
        FakeResult(),  # sticky route upsert
        FakeResult(),  # last_assigned_at update
    ])

    selected = await select_sender(
        session,
        "00000000-0000-4000-8000-000000000001",
        "+48500100201",
        PoolStrategy.round_robin,
    )

    assert selected["id"] == row["id"]
    candidate_sql = session.calls[2][0]
    assert "daily_sms_cap" in candidate_sql
    assert "daily_sms_sent" in candidate_sql
    assert "FOR UPDATE OF n SKIP LOCKED" in candidate_sql
    assert session.calls[3][1]["parts_count"] == 1
    assert "ON CONFLICT (tenant_id, recipient_e164)" in session.calls[4][0]


@pytest.mark.asyncio
async def test_pinned_sender_does_not_fall_back_to_another_number():
    session = FakeSession([
        FakeResult(),
        FakeResult(),
        FakeResult(rows=[]),
    ])

    with pytest.raises(LookupError):
        await select_sender(
            session,
            "00000000-0000-4000-8000-000000000001",
            "+48500100201",
            PoolStrategy.pinned_number_id,
            pinned_id="f4f4f4f4-1111-4111-8111-111111111111",
        )

    assert "n.id = CAST(:pinned_id AS uuid)" in session.calls[2][0]
    assert len(session.calls) == 3


@pytest.mark.asyncio
async def test_invalid_strategy_is_rejected_before_database_access():
    session = FakeSession([])
    with pytest.raises(ValueError):
        await select_sender(
            session,
            "tenant",
            "+48500100201",
            "weighted_magic",
        )
    assert session.calls == []


@pytest.mark.asyncio
async def test_verified_cli_ownership_requires_tenant_active_and_verified_did():
    row = {
        "id": UUID("f4f4f4f4-1111-4111-8111-111111111111"),
        "e164_number": "+48500100200",
        "carrier_id": "carrier-a",
        "sip_trunk_id": "pl_carrier",
        "verified_at": "2026-01-01T00:00:00Z",
        "capabilities": {"voice_out": True},
        "status": "ACTIVE",
    }
    session = FakeSession([FakeResult(rows=[row])])

    selected = await verify_clip_ownership(
        session,
        "00000000-0000-4000-8000-000000000001",
        row["id"],
    )

    assert selected["id"] == row["id"]
    sql = session.calls[0][0]
    assert "tenant_id = CAST(:tenant AS uuid)" in sql
    assert "verified_at IS NOT NULL" in sql
    assert "capabilities @>" in sql
    assert "FOR UPDATE" in sql


@pytest.mark.asyncio
async def test_cli_ownership_rejects_unverified_or_unowned_number():
    session = FakeSession([FakeResult(rows=[])])

    with pytest.raises(HTTPException) as error:
        await verify_clip_ownership(
            session,
            "00000000-0000-4000-8000-000000000001",
            "f4f4f4f4-1111-4111-8111-111111111111",
        )

    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_rotation_moves_all_sticky_routes_and_quarantines_old_did():
    old_id = UUID("f4f4f4f4-1111-4111-8111-111111111111")
    replacement_id = UUID("a5a5a5a5-2222-4222-8222-222222222222")
    replacement = number_row(str(replacement_id))
    session = FakeSession([
        FakeResult(),  # exclusive pool lock
        FakeResult(rows=[{"id": old_id, "status": "ACTIVE"}]),  # old DID
        FakeResult(rows=[
            {"recipient_e164": "+48500100201"},
            {"recipient_e164": "+48500100202"},
        ]),  # existing sticky routes
        FakeResult(rows=[replacement]),  # replacement candidate
        FakeResult(returned=[
            SimpleNamespace(recipient_e164="+48500100201"),
            SimpleNamespace(recipient_e164="+48500100202"),
        ]),  # route update
        FakeResult(),  # replacement last_assigned_at
        FakeResult(),  # quarantine old DID
    ])

    result = await rotate_pool_number(
        session,
        "00000000-0000-4000-8000-000000000001",
        old_id,
        quarantine_current=True,
    )

    assert result["rotated_from_id"] == str(old_id)
    assert result["rotated_to_id"] == str(replacement_id)
    assert result["routes_moved"] == 2
    assert result["quarantined_old"] is True
    assert "pg_advisory_xact_lock(hashtextextended(:key, 0))" in session.calls[0][0]
    assert "FOR UPDATE OF n SKIP LOCKED" in session.calls[3][0]
    assert "status = 'QUARANTINE'" in session.calls[6][0]


@pytest.mark.asyncio
async def test_rotation_fails_without_replacement_before_moving_routes():
    old_id = UUID("f4f4f4f4-1111-4111-8111-111111111111")
    session = FakeSession([
        FakeResult(),  # exclusive pool lock
        FakeResult(rows=[{"id": old_id, "status": "ACTIVE"}]),
        FakeResult(rows=[{"recipient_e164": "+48500100201"}]),
        FakeResult(rows=[]),  # first, non-blocking replacement pass
        FakeResult(rows=[]),  # blocking retry also confirms no replacement
    ])

    with pytest.raises(LookupError, match="No other active"):
        await rotate_pool_number(
            session,
            "00000000-0000-4000-8000-000000000001",
            old_id,
            quarantine_current=True,
        )

    assert len(session.calls) == 5
    assert "FOR UPDATE OF n SKIP LOCKED" in session.calls[3][0]
    assert "FOR UPDATE OF n SKIP LOCKED" not in session.calls[4][0]
    assert not any("status = 'QUARANTINE'" in sql for sql, _ in session.calls)


@pytest.mark.asyncio
async def test_daily_counter_reservation_is_atomic_and_uses_segment_count():
    from app.number_pool import increment_daily_sent

    session = FakeSession([
        FakeResult(rows=[{
            "id": UUID("f4f4f4f4-1111-4111-8111-111111111111"),
            "daily_sms_sent": 7,
            "last_reset_date": "2026-12-26",
            "daily_sms_cap": 2000,
        }])
    ])

    await increment_daily_sent(
        session,
        "00000000-0000-4000-8000-000000000001",
        "f4f4f4f4-1111-4111-8111-111111111111",
        3,
    )

    sql, params = session.calls[0]
    assert "daily_sms_sent = CASE" in sql
    assert "last_reset_date < CURRENT_DATE" in sql
    assert "daily_sms_sent + :parts_count" in sql
    assert "daily_sms_sent <= daily_sms_cap" not in sql
    assert params["parts_count"] == 3


@pytest.mark.asyncio
async def test_daily_counter_rejects_invalid_segment_count_without_database_access():
    from app.number_pool import increment_daily_sent

    session = FakeSession([])
    with pytest.raises(ValueError):
        await increment_daily_sent(
            session,
            "00000000-0000-4000-8000-000000000001",
            "f4f4f4f4-1111-4111-8111-111111111111",
            0,
        )
    assert session.calls == []


@pytest.mark.asyncio
async def test_busy_pool_retries_without_skip_locked_before_returning_exhausted():
    row = number_row()
    session = FakeSession([
        FakeResult(),  # shared pool lock
        FakeResult(),  # recipient lock
        FakeResult(rows=[]),  # first, non-blocking candidate pass
        FakeResult(rows=[row]),  # blocking retry obtains the released DID
        FakeResult(rows=[{"daily_sms_sent": 1, "last_reset_date": "2026-12-26"}]),
        FakeResult(),  # sticky route upsert
        FakeResult(),  # last_assigned_at update
    ])

    selected = await select_sender(
        session,
        "00000000-0000-4000-8000-000000000001",
        "+48500100203",
        PoolStrategy.round_robin,
    )

    assert selected["id"] == row["id"]
    assert "FOR UPDATE OF n SKIP LOCKED" in session.calls[2][0]
    assert "FOR UPDATE OF n SKIP LOCKED" not in session.calls[3][0]


@pytest.mark.asyncio
async def test_multipart_sms_reserves_all_segments():
    row = number_row()
    session = FakeSession([
        FakeResult(),  # shared pool lock
        FakeResult(),  # recipient lock
        FakeResult(rows=[row]),  # candidate
        FakeResult(rows=[{"daily_sms_sent": 9, "last_reset_date": "2026-12-26"}]),
        FakeResult(),  # sticky route
        FakeResult(),  # last_assigned_at
    ])

    selected = await select_sender(
        session,
        "00000000-0000-4000-8000-000000000001",
        "+48500100204",
        PoolStrategy.round_robin,
        parts_count=9,
    )

    assert selected["daily_sms_sent"] == 9
    assert session.calls[2][1]["parts_count"] == 9
    assert session.calls[3][1]["parts_count"] == 9


@pytest.mark.asyncio
async def test_rotation_can_target_one_recipient_and_pin_replacement():
    old_id = UUID("f4f4f4f4-1111-4111-8111-111111111111")
    new_id = UUID("a5a5a5a5-2222-4222-8222-222222222222")
    replacement = number_row(str(new_id))
    session = FakeSession([
        FakeResult(),  # exclusive pool lock
        FakeResult(rows=[{"id": old_id, "status": "ACTIVE"}]),
        FakeResult(),  # target-recipient advisory lock
        FakeResult(rows=[{"recipient_e164": "+48500100205"}]),
        FakeResult(rows=[replacement]),  # explicitly pinned eligible replacement
        FakeResult(returned=[SimpleNamespace(recipient_e164="+48500100205")]),
        FakeResult(),  # replacement last_assigned_at
    ])

    result = await rotate_pool_number(
        session,
        "00000000-0000-4000-8000-000000000001",
        old_id,
        recipient_e164="+48500100205",
        new_number_id=new_id,
    )

    assert result["routes_moved"] == 1
    assert result["recipient_e164"] == "+48500100205"
    assert session.calls[4][1]["pinned_id"] == str(new_id)
    assert session.calls[5][1]["recipient"] == "+48500100205"
