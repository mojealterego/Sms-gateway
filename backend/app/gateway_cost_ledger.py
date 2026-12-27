"""Append-only PLN cost ledger and tenant billing helpers."""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class GatewayCostLedger:
    async def record_android_sms(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        device_id: str,
        sim_id: str,
        number_id: str,
        message_id: str,
        segment_count: int,
        sms_cost_micropln: int,
    ) -> None:
        if segment_count < 1 or segment_count > 10 or sms_cost_micropln < 0:
            raise ValueError("Invalid SMS cost quantity or unit price")

        if sms_cost_micropln > 0:
            await db.execute(
                text("""
                  INSERT INTO gateway_cost_ledger(
                    tenant_id,gateway_device_id,gateway_sim_id,number_id,message_id,
                    entry_type,direction,amount_micropln,quantity,unit,source,
                    external_reference,description
                  )
                  VALUES(
                    CAST(:tenant AS uuid),CAST(:device AS uuid),CAST(:sim AS uuid),
                    CAST(:number AS uuid),CAST(:message AS uuid),
                    'SMS_USAGE','COST',:amount,:quantity,'segment',
                    'ANDROID_WEBHOOK',:reference,'Android SIM SMS usage'
                  )
                  ON CONFLICT(external_reference) DO NOTHING
                """),
                {
                    "tenant": tenant_id,
                    "device": device_id,
                    "sim": sim_id,
                    "number": number_id,
                    "message": message_id,
                    "amount": sms_cost_micropln * segment_count,
                    "quantity": segment_count,
                    "reference": f"android-sms-cost:{message_id}",
                },
            )

        charge = (await db.execute(
            text("""
              SELECT sms_charge_micropln
              FROM gateway_tenant_pricing
              WHERE tenant_id=CAST(:tenant AS uuid)
            """),
            {"tenant": tenant_id},
        )).scalar_one_or_none()
        charge_micropln = int(charge or 0)
        if charge_micropln > 0:
            await db.execute(
                text("""
                  INSERT INTO gateway_cost_ledger(
                    tenant_id,gateway_device_id,gateway_sim_id,number_id,message_id,
                    entry_type,direction,amount_micropln,quantity,unit,source,
                    external_reference,description
                  )
                  VALUES(
                    CAST(:tenant AS uuid),CAST(:device AS uuid),CAST(:sim AS uuid),
                    CAST(:number AS uuid),CAST(:message AS uuid),
                    'USER_CHARGE','CHARGE',:amount,:quantity,'segment',
                    'ANDROID_WEBHOOK',:reference,'SMS usage charged to tenant'
                  )
                  ON CONFLICT(external_reference) DO NOTHING
                """),
                {
                    "tenant": tenant_id,
                    "device": device_id,
                    "sim": sim_id,
                    "number": number_id,
                    "message": message_id,
                    "amount": charge_micropln * segment_count,
                    "quantity": segment_count,
                    "reference": f"android-sms-charge:{message_id}",
                },
            )

    async def record_manual_entry(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        entry_type: str,
        direction: str,
        amount_micropln: int,
        external_reference: str,
        gateway_device_id: str | None = None,
        gateway_sim_id: str | None = None,
        description: str | None = None,
        quantity: float = 1,
        unit: str = "item",
    ) -> dict[str, Any]:
        allowed_types = {
            "SIM_SUBSCRIPTION",
            "DEVICE_PURCHASE",
            "TOP_UP",
            "USER_CHARGE",
            "ADJUSTMENT",
        }
        if entry_type not in allowed_types or direction not in {"COST", "CHARGE"}:
            raise ValueError("Unsupported cost ledger entry type")
        if amount_micropln < 0 or len(external_reference) not in range(1, 161):
            raise ValueError("Invalid amount or external reference")
        if quantity < 0 or not unit or len(unit) > 24:
            raise ValueError("Invalid quantity or unit")
        row = (await db.execute(
            text("""
              INSERT INTO gateway_cost_ledger(
                tenant_id,gateway_device_id,gateway_sim_id,entry_type,direction,
                amount_micropln,quantity,unit,source,external_reference,description
              )
              VALUES(
                CAST(:tenant AS uuid),
                CAST(:device AS uuid),
                CAST(:sim AS uuid),
                :entry_type,:direction,:amount,:quantity,:unit,
                'MANUAL',:reference,:description
              )
              ON CONFLICT(external_reference) DO NOTHING
              RETURNING id,entry_type,direction,amount_micropln,quantity,unit,
                        external_reference,occurred_at
            """),
            {
                "tenant": tenant_id,
                "device": gateway_device_id,
                "sim": gateway_sim_id,
                "entry_type": entry_type,
                "direction": direction,
                "amount": amount_micropln,
                "quantity": quantity,
                "unit": unit,
                "reference": external_reference,
                "description": description,
            },
        )).mappings().first()
        if row is None:
            existing = (await db.execute(
                text("""
                  SELECT id,entry_type,direction,amount_micropln,quantity,unit,
                         external_reference,occurred_at
                  FROM gateway_cost_ledger
                  WHERE external_reference=:reference AND tenant_id=CAST(:tenant AS uuid)
                """),
                {"reference": external_reference, "tenant": tenant_id},
            )).mappings().first()
            if existing is None:
                raise ValueError("External reference already belongs to another tenant")
            if (
                existing["entry_type"] != entry_type
                or existing["direction"] != direction
                or int(existing["amount_micropln"]) != amount_micropln
                or existing["quantity"] != quantity
                or existing["unit"] != unit
            ):
                raise ValueError("External reference was already used with different ledger values")
            return dict(existing)
        return dict(row)


gateway_cost_ledger = GatewayCostLedger()
