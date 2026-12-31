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
        number_id: str | None = None,
        source_e164: str | None = None,
        parts_count: int,
    ) -> dict[str, Any]:
        if not 1 <= parts_count <= 10:
            raise ValueError("parts_count must be between 1 and 10")
        # Lock order is always device -> SIM. SIM inventory sync and device
        # quarantine use the same order, preventing a device/SIM deadlock.
        owner = (await db.execute(
            text("""
              SELECT gateway_device_id
              FROM gateway_sims
              WHERE id=CAST(:sim AS uuid)
                AND tenant_id=CAST(:tenant AS uuid)
            """),
            {"sim": gateway_sim_id, "tenant": tenant_id},
        )).mappings().first()
        if owner is None:
            raise LookupError("Android SIM/device is offline or not registered for this tenant")

        device = (await db.execute(
            text("""
              SELECT id
              FROM gateway_devices
              WHERE id=CAST(:device AS uuid)
                AND tenant_id=CAST(:tenant AS uuid)
                AND status='ONLINE'
              FOR SHARE
            """),
            {
                "device": str(owner["gateway_device_id"]),
                "tenant": tenant_id,
            },
        )).scalar_one_or_none()
        if device is None:
            raise LookupError("Android device is offline, quarantined or disabled")

        current = (await db.execute(
            text("""
              SELECT id
              FROM gateway_sims
              WHERE id=CAST(:sim AS uuid)
                AND tenant_id=CAST(:tenant AS uuid)
                AND gateway_device_id=CAST(:device AS uuid)
                AND status='ACTIVE'
              FOR UPDATE
            """),
            {
                "sim": gateway_sim_id,
                "tenant": tenant_id,
                "device": str(owner["gateway_device_id"]),
            },
        )).mappings().first()
        if current is None:
            raise LookupError("Android SIM is offline, quarantined or disabled")

        number = (await db.execute(
            text("""
              SELECT id
              FROM number_pool
              WHERE id=CAST(:number_id AS uuid)
                AND tenant_id=CAST(:tenant AS uuid)
                AND gateway_sim_id=CAST(:sim AS uuid)
                AND e164_number=:source_e164
                AND status='ACTIVE'
                AND verified_at IS NOT NULL
                AND sms_transport='ANDROID'
                AND capabilities->>'sms_mt'='true'
              FOR UPDATE
            """),
            {
                "number_id": number_id,
                "tenant": tenant_id,
                "sim": gateway_sim_id,
                "source_e164": source_e164,
            },
        )).mappings().first()
        if number is None:
            raise LookupError("Android sender number is no longer active, verified or MT-capable")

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
                AND EXISTS (
                  SELECT 1
                  FROM number_pool n
                  WHERE n.gateway_sim_id=s.id
                    AND n.id=CAST(:number_id AS uuid)
                    AND n.tenant_id=s.tenant_id
                    AND n.e164_number=:source_e164
                    AND n.status='ACTIVE'
                    AND n.verified_at IS NOT NULL
                    AND n.sms_transport='ANDROID'
                    AND n.capabilities->>'sms_mt'='true'
                )
                AND (
                  CASE WHEN s.last_reset_date < CURRENT_DATE
                       THEN 0 ELSE s.daily_sms_sent END
                  + :parts
                ) <= s.daily_sms_cap
              RETURNING s.id,s.gateway_device_id,s.sim_number,s.phone_number,
                        s.daily_sms_cap,s.daily_sms_sent,s.sms_cost_micropln,
                        s.monthly_cost_micropln
            """),
            {
                "sim": gateway_sim_id,
                "tenant": tenant_id,
                "number_id": number_id,
                "source_e164": source_e164,
                "parts": parts_count,
            },
        )
        row = result.mappings().first()
        if row is None:
            raise LookupError("Android SIM is offline, unverified, or has exhausted its daily SMS capacity")
        return dict(row)

    async def release_capacity(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        gateway_sim_id: str,
        parts_count: int,
    ) -> None:
        """Refund a reservation only for a definitive provider rejection on the same UTC day."""
        if not 1 <= parts_count <= 10:
            raise ValueError("parts_count must be between 1 and 10")
        await db.execute(
            text("""
              UPDATE gateway_sims
              SET daily_sms_sent=GREATEST(0,daily_sms_sent-:parts),
                  updated_at=now()
              WHERE id=CAST(:sim AS uuid)
                AND tenant_id=CAST(:tenant AS uuid)
                AND last_reset_date=CURRENT_DATE
            """),
            {
                "sim": gateway_sim_id,
                "tenant": tenant_id,
                "parts": parts_count,
            },
        )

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
