"""Background health checks for Android devices and their SIM inventory."""
from __future__ import annotations

import asyncio
import json
import logging

from sqlalchemy import text

from .android_gateway import ANDROID_WEBHOOK_EVENTS, AndroidGatewayProvider
from .config import settings
from .db import SessionLocal
from .gateway_device_registry import gateway_device_registry
from .ws_manager import ws_manager

logger = logging.getLogger("gateway.android_health")


async def monitor_gateway_devices_once() -> dict[str, int]:
    async with SessionLocal() as db:
        rows = (await db.execute(
            text("""
              SELECT id,tenant_id,status
              FROM gateway_devices
              WHERE status NOT IN ('DISABLED','QUARANTINE')
              ORDER BY last_health_check_at NULLS FIRST,created_at,id
              LIMIT 100
            """)
        )).mappings().all()
        devices = [dict(row) for row in rows]

    online = 0
    offline = 0
    for device in devices:
        device_id = str(device["id"])
        tenant_id = str(device["tenant_id"])
        registered: list[str] = []
        reachable = False
        try:
            async with SessionLocal() as db:
                credentials = await gateway_device_registry.get_credentials(
                    db,
                    tenant_id=tenant_id,
                    device_id=device_id,
                )
                await db.rollback()
            provider = AndroidGatewayProvider(credentials)
            callback_url = (
                settings.android_gateway_webhook_base_url.rstrip("/")
                + "/internal/android/webhooks/"
                + device_id
            )
            registered = await provider.register_webhooks(
                callback_url,
                device_id=device_id,
            )
            webhooks_ready = set(registered) == set(ANDROID_WEBHOOK_EVENTS)

            provider_devices = await provider.list_devices()
            if credentials.provider_device_id:
                matching_devices = [
                    item for item in provider_devices
                    if item.get("id") == credentials.provider_device_id
                ]
            elif credentials.api_mode == "LOCAL" and len(provider_devices) == 1:
                matching_devices = provider_devices
            else:
                matching_devices = []

            if len(matching_devices) != 1:
                raise RuntimeError("Android provider device identity is missing or ambiguous")

            provider_device = matching_devices[0]
            provider_id = provider_device.get("id")
            sim_cards = provider_device.get("simCards")
            if (
                not isinstance(provider_id, str)
                or not 1 <= len(provider_id) <= 21
                or not isinstance(sim_cards, list)
            ):
                raise RuntimeError("Android provider device inventory is incomplete")

            async with SessionLocal() as db:
                await gateway_device_registry.sync_sim_cards(
                    db,
                    tenant_id=tenant_id,
                    device_id=device_id,
                    provider_device_id=provider_id,
                    sim_cards=sim_cards,
                )

            provider_health = await provider.health_status()
            reachable = provider_health in {"pass", "warn"}
            healthy = webhooks_ready and provider_health == "pass"
            status = (
                "ONLINE" if healthy
                else "PENDING" if reachable
                else "OFFLINE"
            )
            error_code = (
                None if healthy
                else "ANDROID_DEVICE_DEGRADED" if provider_health == "warn"
                else "ANDROID_WEBHOOK_REGISTRATION_INCOMPLETE" if provider_health == "pass"
                else "ANDROID_HEALTH_CHECK_FAILED"
            )
        except Exception as exc:
            healthy = False
            status = "OFFLINE"
            error_code = getattr(exc, "error_code", "ANDROID_HEALTH_CHECK_FAILED")

        async with SessionLocal() as db:
            async with db.begin():
                await db.execute(
                    text("""
                      UPDATE gateway_devices
                      SET status=:status,
                          last_health_check_at=now(),
                          last_seen_at=CASE WHEN :reachable THEN now() ELSE last_seen_at END,
                          last_health_ok_at=CASE WHEN :healthy THEN now() ELSE last_health_ok_at END,
                          last_error_code=:error,
                          registered_webhooks=CAST(:events AS jsonb),
                          updated_at=now()
                      WHERE id=CAST(:id AS uuid)
                        AND status NOT IN ('DISABLED','QUARANTINE')
                    """),
                    {
                        "status": status,
                        "healthy": healthy,
                        "reachable": reachable,
                        "error": error_code,
                        "events": json.dumps(registered),
                        "id": device_id,
                    },
                )
                await db.execute(
                    text("""
                      UPDATE gateway_sims
                      SET status=CASE
                            WHEN NOT :healthy AND status='ACTIVE' THEN 'OFFLINE'
                            ELSE status
                          END,
                          updated_at=now()
                      WHERE gateway_device_id=CAST(:id AS uuid)
                    """),
                    {"healthy": healthy, "id": device_id},
                )

        if healthy:
            online += 1
        else:
            offline += 1

        try:
            await ws_manager.publish(
                tenant_id,
                {
                    "type": "gateway.device_status",
                    "device_id": device_id,
                    "status": status,
                    "error_code": error_code,
                },
            )
        except Exception as exc:
            logger.warning(
                "android_gateway_ws_failed device_id=%s error_type=%s",
                device_id,
                type(exc).__name__,
            )

    return {"checked": len(devices), "online": online, "offline": offline}


async def run_gateway_health_monitor(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await monitor_gateway_devices_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "android_gateway_health_monitor_failed error_type=%s",
                type(exc).__name__,
            )
        try:
            await asyncio.wait_for(
                stop.wait(),
                timeout=settings.android_gateway_health_interval_seconds,
            )
        except asyncio.TimeoutError:
            continue
