"""SIM-level reservation and tenant-safe Android number selection helpers."""
from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class SimNumberPool:
    async def reserve_capacity(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        gateway_sim_id: str,
        parts_count: int,
    ) -> dict[str, Any]:
        if not 1 <= parts_count <= 10:
            raise ValueError("parts_count must be between 1 and 10")
        result = await db.execute(
            text("""
              UPDATE gateway_sims s
              SET daily_sms_sent = CASE
                    WHEN s.last_reset_date < CURRENT_DATE THEN :parts
                    ELSE s.daily_sms_sent + :parts
                  END,
                  last_reset_date=CURRENT_DATE,
                  updated_at=now()
              FROM gateway_devices d
              WHERE s.id=CAST(:sim AS uuid)
                AND s.tenant_id=CAST(:tenant AS uuid)
                AND d.id=s.gateway_device_id
                AND s.status='ACTIVE'
                AND d.status='ONLINE'
                AND (
                  CASE WHEN s.last_reset_date < CURRENT_DATE
                       THEN 0 ELSE s.daily_sms_sent END
                  + :parts
                ) <= s.daily_sms_cap
              RETURNING s.id,s.gateway_device_id,s.sim_number,s.phone_number,
                        s.daily_sms_cap,s.daily_sms_sent,s.sms_cost_micropln,
                        s.monthly_cost_micropln
            """),
            {"sim": gateway_sim_id, "tenant": tenant_id, "parts": parts_count},
        )
        row = result.mappings().first()
        if row is None:
            raise LookupError("Android SIM is offline, unverified, or has exhausted its daily SMS capacity")
        return dict(row)

    async def get_sim_context(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        gateway_sim_id: str,
    ) -> dict[str, Any] | None:
        row = (await db.execute(
            text("""
              SELECT s.id,s.gateway_device_id,s.sim_number,s.phone_number,
                     s.status AS sim_status,d.status AS device_status,
                     d.api_mode,d.api_base_url
              FROM gateway_sims s
              JOIN gateway_devices d ON d.id=s.gateway_device_id
              WHERE s.id=CAST(:sim AS uuid)
                AND s.tenant_id=CAST(:tenant AS uuid)
            """),
            {"sim": gateway_sim_id, "tenant": tenant_id},
        )).mappings().first()
        return dict(row) if row else None


sim_number_pool = SimNumberPool()
