"""Tenant-scoped registry for Android gateway devices and SIM inventory."""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .android_gateway import (
    ANDROID_WEBHOOK_EVENTS,
    AndroidGatewayCredentials,
    AndroidGatewayProvider,
    validate_android_gateway_base_url,
)
from .config import settings
from .gateway_crypto import (
    decrypt_device_secret,
    encrypt_device_secret,
    fingerprint_device_identifier,
)

E164_PL = re.compile(r"^\+48[1-9][0-9]{8}$")


def _callback_url(device_id: str) -> str:
    base = settings.android_gateway_webhook_base_url.strip().rstrip("/")
    if not base:
        raise ValueError("ANDROID_GATEWAY_WEBHOOK_BASE_URL must be configured before registering devices")
    return f"{base}/internal/android/webhooks/{device_id}"


class GatewayDeviceRegistry:
    async def create_device(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        display_name: str,
        api_mode: str,
        api_base_url: str,
        auth_username: str,
        auth_password: str,
        webhook_signing_key: str,
        provider_device_id: str | None = None,
    ) -> dict[str, Any]:
        if api_mode not in {"LOCAL", "PRIVATE"}:
            raise ValueError("api_mode must be LOCAL or PRIVATE")
        if api_mode == "PRIVATE" and not provider_device_id:
            raise ValueError("provider_device_id is required for Private API mode")
        if not display_name.strip() or len(display_name) > 80:
            raise ValueError("display_name must contain 1-80 characters")
        if not auth_username or len(auth_username) > 128:
            raise ValueError("Android Basic Auth username is required")
        if len(auth_password) < 12:
            raise ValueError("Android Basic Auth password must contain at least 12 characters")
        if len(webhook_signing_key) < 32 or len(webhook_signing_key) > 256:
            raise ValueError("Android webhook signing key must contain 32-256 characters")

        normalized_url = validate_android_gateway_base_url(
            api_base_url,
            api_mode=api_mode,
        )
        _callback_url("validation")
        device_id = str(uuid.uuid4())
        auth_cipher = encrypt_device_secret(
            auth_password,
            context=f"gateway:{tenant_id}:{device_id}:basic-auth",
        )
        webhook_cipher = encrypt_device_secret(
            webhook_signing_key,
            context=f"gateway:{tenant_id}:{device_id}:webhook-hmac",
        )

        async with db.begin():
            await db.execute(
                text("""
                  INSERT INTO gateway_devices(
                    id,tenant_id,display_name,api_mode,api_base_url,auth_username,
                    auth_password_ciphertext,webhook_signing_key_ciphertext,
                    provider_device_id,status
                  )
                  VALUES(
                    CAST(:id AS uuid),CAST(:tenant AS uuid),:name,:mode,:url,:username,
                    :auth_cipher,:webhook_cipher,:provider_device_id,'PENDING'
                  )
                """),
                {
                    "id": device_id,
                    "tenant": tenant_id,
                    "name": display_name.strip(),
                    "mode": api_mode,
                    "url": normalized_url,
                    "username": auth_username,
                    "auth_cipher": auth_cipher,
                    "webhook_cipher": webhook_cipher,
                    "provider_device_id": provider_device_id,
                },
            )

        callback = _callback_url(device_id)
        credentials = AndroidGatewayCredentials(
            base_url=normalized_url,
            api_mode=api_mode,
            username=auth_username,
            password=auth_password,
            provider_device_id=provider_device_id,
        )
        provider = AndroidGatewayProvider(credentials)
        registered: list[str] = []
        registration_error: str | None = None
        try:
            registered = await provider.register_webhooks(callback, device_id=device_id)
        except Exception as exc:
            registration_error = (
                exc.error_code if hasattr(exc, "error_code") else "WEBHOOK_REGISTRATION_FAILED"
            )

        async with db.begin():
            await db.execute(
                text("""
                  UPDATE gateway_devices
                  SET registered_webhooks=CAST(:events AS jsonb),
                      last_error_code=:error,
                      updated_at=now()
                  WHERE id=CAST(:id AS uuid) AND tenant_id=CAST(:tenant AS uuid)
                """),
                {
                    "events": json.dumps(registered),
                    "error": registration_error,
                    "id": device_id,
                    "tenant": tenant_id,
                },
            )

        return {
            "id": device_id,
            "display_name": display_name.strip(),
            "api_mode": api_mode,
            "status": "PENDING",
            "callback_url": callback,
            "registered_webhooks": registered,
            "registration_error_code": registration_error,
        }

    async def get_credentials(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        device_id: str,
    ) -> AndroidGatewayCredentials:
        row = (await db.execute(
            text("""
              SELECT id,api_mode,api_base_url,auth_username,auth_password_ciphertext,
                     provider_device_id,status
              FROM gateway_devices
              WHERE id=CAST(:id AS uuid) AND tenant_id=CAST(:tenant AS uuid)
            """),
            {"id": device_id, "tenant": tenant_id},
        )).mappings().first()
        if row is None:
            raise LookupError("Android gateway device not found")
        if row["status"] in {"DISABLED", "QUARANTINE"}:
            raise LookupError("Android gateway device is not eligible")
        password = decrypt_device_secret(
            row["auth_password_ciphertext"],
            context=f"gateway:{tenant_id}:{device_id}:basic-auth",
        )
        return AndroidGatewayCredentials(
            base_url=row["api_base_url"],
            api_mode=row["api_mode"],
            username=row["auth_username"],
            password=password,
            provider_device_id=row["provider_device_id"],
        )

    async def get_webhook_signing_key(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        device_id: str,
    ) -> tuple[str, str | None]:
        row = (await db.execute(
            text("""
              SELECT webhook_signing_key_ciphertext,provider_device_id,status
              FROM gateway_devices
              WHERE id=CAST(:id AS uuid) AND tenant_id=CAST(:tenant AS uuid)
            """),
            {"id": device_id, "tenant": tenant_id},
        )).mappings().first()
        if row is None:
            raise LookupError("Android gateway device not found")
        key = decrypt_device_secret(
            row["webhook_signing_key_ciphertext"],
            context=f"gateway:{tenant_id}:{device_id}:webhook-hmac",
        )
        return key, row["provider_device_id"]

    async def list_devices(self, db: AsyncSession, *, tenant_id: str) -> list[dict[str, Any]]:
        rows = (await db.execute(
            text("""
              SELECT d.id,d.display_name,d.api_mode,d.status,d.provider_device_id,
                     d.last_seen_at,d.last_health_check_at,d.last_health_ok_at,
                     d.last_error_code,d.registered_webhooks,d.created_at,
                     COUNT(s.id) AS sim_count
              FROM gateway_devices d
              LEFT JOIN gateway_sims s ON s.gateway_device_id=d.id
              WHERE d.tenant_id=CAST(:tenant AS uuid)
              GROUP BY d.id
              ORDER BY d.created_at DESC,d.id
              LIMIT 200
            """),
            {"tenant": tenant_id},
        )).mappings().all()
        return [dict(row) for row in rows]

    async def list_sims(self, db: AsyncSession, *, tenant_id: str) -> list[dict[str, Any]]:
        rows = (await db.execute(
            text("""
              SELECT s.id,s.gateway_device_id,d.display_name AS device_name,
                     s.sim_number,s.slot_index,s.phone_number,s.carrier_name,
                     s.iccid_last4,s.status,s.daily_sms_cap,s.daily_sms_sent,
                     s.monthly_cost_micropln,s.sms_cost_micropln,s.last_seen_at,
                     n.id AS number_id,n.status AS number_status,n.verified_at
              FROM gateway_sims s
              JOIN gateway_devices d ON d.id=s.gateway_device_id
              LEFT JOIN number_pool n ON n.gateway_sim_id=s.id
              WHERE s.tenant_id=CAST(:tenant AS uuid)
              ORDER BY d.display_name,s.sim_number
              LIMIT 500
            """),
            {"tenant": tenant_id},
        )).mappings().all()
        return [dict(row) for row in rows]

    async def sync_sim_cards(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        device_id: str,
        provider_device_id: str,
        sim_cards: list[dict[str, Any]],
    ) -> int:
        if not isinstance(sim_cards, list) or len(sim_cards) > 3:
            raise ValueError("simCards must contain at most three entries")
        async with db.begin():
            device = (await db.execute(
                text("""
                  SELECT id,provider_device_id,status,registered_webhooks
                  FROM gateway_devices
                  WHERE id=CAST(:id AS uuid) AND tenant_id=CAST(:tenant AS uuid)
                  FOR UPDATE
                """),
                {"id": device_id, "tenant": tenant_id},
            )).mappings().first()
            if device is None:
                raise LookupError("Android gateway device not found")
            if device["status"] in {"DISABLED", "QUARANTINE"}:
                raise LookupError("Android gateway device is disabled or quarantined")
            if device["provider_device_id"] and device["provider_device_id"] != provider_device_id:
                raise ValueError("Android provider device identity changed")
            await db.execute(
                text("""
                  UPDATE gateway_devices
                  SET provider_device_id=:provider_id,
                      status=CASE
                        WHEN CAST(:webhooks_ready AS boolean) THEN 'ONLINE'
                        ELSE 'PENDING'
                      END,
                      last_seen_at=now(),last_health_ok_at=now(),
                      last_error_code=CASE
                        WHEN CAST(:webhooks_ready AS boolean) THEN NULL
                        ELSE 'ANDROID_WEBHOOK_REGISTRATION_INCOMPLETE'
                      END,
                      updated_at=now()
                  WHERE id=CAST(:id AS uuid)
                """),
                {
                    "provider_id": provider_device_id,
                    "webhooks_ready": set(device["registered_webhooks"] or []) >= set(ANDROID_WEBHOOK_EVENTS),
                    "id": device_id,
                },
            )
            active_numbers: list[int] = []
            for card in sim_cards:
                if not isinstance(card, dict):
                    continue
                try:
                    sim_number = int(card["simNumber"])
                    slot_index = int(card.get("slotIndex", sim_number - 1))
                except (KeyError, TypeError, ValueError):
                    continue
                if not 1 <= sim_number <= 3 or not 0 <= slot_index <= 2:
                    continue
                active_numbers.append(sim_number)

                raw_phone = card.get("phoneNumber")
                phone = raw_phone.strip() if isinstance(raw_phone, str) and raw_phone.strip() else None
                if phone and not E164_PL.fullmatch(phone):
                    phone = None

                raw_iccid = card.get("iccid")
                digits = re.sub(r"\D", "", raw_iccid) if isinstance(raw_iccid, str) else ""
                valid_iccid = 15 <= len(digits) <= 22
                iccid_last4 = digits[-4:] if valid_iccid else None
                iccid_fingerprint = (
                    fingerprint_device_identifier(
                        digits,
                        context=f"gateway:{tenant_id}:{device_id}:sim:{sim_number}:iccid",
                    )
                    if valid_iccid
                    else None
                )

                existing = (await db.execute(
                    text("""
                      SELECT id,phone_number,iccid_fingerprint,status
                      FROM gateway_sims
                      WHERE gateway_device_id=CAST(:device AS uuid)
                        AND sim_number=:sim
                      FOR UPDATE
                    """),
                    {"device": device_id, "sim": sim_number},
                )).mappings().first()

                identity_changed = bool(
                    existing
                    and (
                        (
                            existing["iccid_fingerprint"] is not None
                            and (
                                iccid_fingerprint is None
                                or existing["iccid_fingerprint"] != iccid_fingerprint
                            )
                        )
                        or (
                            existing["phone_number"] is not None
                            and phone is not None
                            and existing["phone_number"] != phone
                        )
                    )
                )
                keep_quarantine = bool(
                    existing
                    and existing["status"] in {"QUARANTINE", "DISABLED"}
                )
                sim_status = (
                    "QUARANTINE"
                    if identity_changed or keep_quarantine
                    else "ACTIVE"
                )

                carrier = card.get("carrierName")
                carrier = carrier.strip()[:80] if isinstance(carrier, str) and carrier.strip() else None
                await db.execute(
                    text("""
                      INSERT INTO gateway_sims(
                        tenant_id,gateway_device_id,sim_number,slot_index,phone_number,
                        carrier_name,iccid_last4,iccid_fingerprint,status,last_seen_at,updated_at
                      )
                      VALUES(
                        CAST(:tenant AS uuid),CAST(:device AS uuid),:sim,:slot,:phone,
                        :carrier,:iccid,:fingerprint,:status,now(),now()
                      )
                      ON CONFLICT(gateway_device_id,sim_number)
                      DO UPDATE SET
                        slot_index=EXCLUDED.slot_index,
                        phone_number=COALESCE(EXCLUDED.phone_number,gateway_sims.phone_number),
                        carrier_name=COALESCE(EXCLUDED.carrier_name,gateway_sims.carrier_name),
                        iccid_last4=COALESCE(EXCLUDED.iccid_last4,gateway_sims.iccid_last4),
                        iccid_fingerprint=COALESCE(EXCLUDED.iccid_fingerprint,gateway_sims.iccid_fingerprint),
                        status=CASE
                          WHEN gateway_sims.status IN ('QUARANTINE','DISABLED')
                            THEN gateway_sims.status
                          WHEN EXCLUDED.status='QUARANTINE'
                            THEN 'QUARANTINE'
                          ELSE 'ACTIVE'
                        END,
                        last_seen_at=now(),updated_at=now()
                    """),
                    {
                        "tenant": tenant_id,
                        "device": device_id,
                        "sim": sim_number,
                        "slot": slot_index,
                        "phone": phone,
                        "carrier": carrier,
                        "iccid": iccid_last4,
                        "fingerprint": iccid_fingerprint,
                        "status": sim_status,
                    },
                )

                if identity_changed:
                    await db.execute(
                        text("""
                          UPDATE number_pool
                          SET status='QUARANTINE',verified_at=NULL
                          WHERE gateway_sim_id=(
                            SELECT id FROM gateway_sims
                            WHERE gateway_device_id=CAST(:device AS uuid)
                              AND sim_number=:sim
                          )
                        """),
                        {"device": device_id, "sim": sim_number},
                    )

            await db.execute(
                text("""
                  UPDATE gateway_sims
                  SET status='OFFLINE',updated_at=now()
                  WHERE gateway_device_id=CAST(:device AS uuid)
                    AND status='ACTIVE'
                    AND (
                      cardinality(CAST(:active AS smallint[])) = 0
                      OR sim_number <> ALL(CAST(:active AS smallint[]))
                    )
                """),
                {"device": device_id, "active": active_numbers},
            )
        return len(active_numbers)

    async def resolve_sim(
        self,
        db: AsyncSession,
        *,
        device_id: str,
        sim_number: int,
    ) -> dict[str, Any] | None:
        return (await db.execute(
            text("""
              SELECT s.id AS gateway_sim_id,s.tenant_id,s.phone_number,
                     s.status AS sim_status,d.status AS device_status,
                     n.id AS number_id,n.e164_number,n.status AS number_status,
                     n.verified_at,n.capabilities,n.sms_transport
              FROM gateway_sims s
              JOIN gateway_devices d ON d.id=s.gateway_device_id
              LEFT JOIN number_pool n ON n.gateway_sim_id=s.id
              WHERE s.gateway_device_id=CAST(:device AS uuid)
                AND s.sim_number=:sim
                AND s.tenant_id=d.tenant_id
              LIMIT 1
            """),
            {"device": device_id, "sim": sim_number},
        )).mappings().first()


gateway_device_registry = GatewayDeviceRegistry()
