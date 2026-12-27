"""Authenticated, replay-protected Android Gateway webhook receiver."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from sqlalchemy import text

from .config import settings
from .android_gateway import android_webhook_id
from .db import SessionLocal
from .gateway_device_registry import gateway_device_registry

SIGNATURE_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_WEBHOOK_BODY_BYTES = 256 * 1024
PROCESSING_LEASE_SECONDS = 300


class AndroidWebhookError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        http_status: int,
        error_code: str,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.error_code = error_code


class AndroidWebhookReceiver:
    def verify_signature(
        self,
        *,
        signing_key: str,
        raw_body: bytes,
        signature: str,
        timestamp: str,
        now: int | None = None,
    ) -> None:
        if not isinstance(raw_body, bytes) or not 1 <= len(raw_body) <= MAX_WEBHOOK_BODY_BYTES:
            raise AndroidWebhookError(
                "Invalid Android webhook body size",
                http_status=413,
                error_code="ANDROID_WEBHOOK_BODY_SIZE",
            )
        if not isinstance(timestamp, str) or not timestamp.isascii() or not timestamp.isdigit():
            raise AndroidWebhookError(
                "Invalid Android webhook timestamp",
                http_status=401,
                error_code="ANDROID_WEBHOOK_TIMESTAMP",
            )
        if not SIGNATURE_RE.fullmatch(signature or ""):
            raise AndroidWebhookError(
                "Invalid Android webhook signature",
                http_status=401,
                error_code="ANDROID_WEBHOOK_SIGNATURE",
            )

        try:
            event_time = int(timestamp)
        except ValueError as exc:
            raise AndroidWebhookError(
                "Invalid Android webhook timestamp",
                http_status=401,
                error_code="ANDROID_WEBHOOK_TIMESTAMP",
            ) from exc
        current = int(time.time()) if now is None else int(now)
        if abs(current - event_time) > settings.android_gateway_webhook_max_age_seconds:
            raise AndroidWebhookError(
                "Android webhook timestamp is outside the accepted time window",
                http_status=401,
                error_code="ANDROID_WEBHOOK_STALE",
            )

        # Android SMS Gateway signs the exact raw body followed by the decimal Unix timestamp.
        expected = hmac.new(
            signing_key.encode("utf-8"),
            raw_body + timestamp.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, signature.lower()):
            raise AndroidWebhookError(
                "Invalid Android webhook signature",
                http_status=401,
                error_code="ANDROID_WEBHOOK_SIGNATURE",
            )

    async def handle(
        self,
        *,
        device_id: str,
        raw_body: bytes,
        signature: str,
        timestamp: str,
        process_event: Callable[[str, str, dict[str, Any]], Awaitable[None]],
    ) -> dict[str, Any]:
        try:
            normalized_device_id = str(UUID(device_id))
        except (ValueError, TypeError) as exc:
            raise AndroidWebhookError(
                "Invalid Android device id",
                http_status=404,
                error_code="ANDROID_DEVICE_NOT_FOUND",
            ) from exc

        async with SessionLocal() as db:
            try:
                signing_key, expected_provider_id = await gateway_device_registry.get_webhook_signing_key(
                    db,
                    tenant_id=await self._tenant_for_device(db, normalized_device_id),
                    device_id=normalized_device_id,
                )
            except LookupError as exc:
                raise AndroidWebhookError(
                    "Android device not found",
                    http_status=404,
                    error_code="ANDROID_DEVICE_NOT_FOUND",
                ) from exc
            await db.rollback()

        self.verify_signature(
            signing_key=signing_key,
            raw_body=raw_body,
            signature=signature,
            timestamp=timestamp,
        )

        try:
            envelope = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AndroidWebhookError(
                "Malformed Android webhook JSON",
                http_status=400,
                error_code="ANDROID_WEBHOOK_JSON",
            ) from exc

        if not isinstance(envelope, dict):
            raise AndroidWebhookError(
                "Android webhook envelope must be an object",
                http_status=400,
                error_code="ANDROID_WEBHOOK_ENVELOPE",
            )

        provider_event_id = envelope.get("id")
        provider_device_id = envelope.get("deviceId")
        webhook_id = envelope.get("webhookId")
        event_type = envelope.get("event")
        payload = envelope.get("payload")

        if (
            not isinstance(provider_event_id, str)
            or not 1 <= len(provider_event_id) <= 128
            or not isinstance(webhook_id, str)
            or not 1 <= len(webhook_id) <= 36
            or not isinstance(provider_device_id, str)
            or not 1 <= len(provider_device_id) <= 21
            or not isinstance(event_type, str)
            or len(event_type) > 48
            or not isinstance(payload, dict)
        ):
            raise AndroidWebhookError(
                "Android webhook is missing required envelope fields",
                http_status=400,
                error_code="ANDROID_WEBHOOK_ENVELOPE",
            )
        if event_type not in {
            "sms:received",
            "sms:sent",
            "sms:delivered",
            "sms:failed",
            "sms:cancelled",
            "message:sent",
            "message:delivered",
            "message:failed",
            "message:cancelled",
            "app:started",
            "system:ping",
        }:
            raise AndroidWebhookError(
                "Unsupported Android webhook event",
                http_status=400,
                error_code="ANDROID_WEBHOOK_EVENT",
            )

        canonical_event_type = {
            "message:sent": "sms:sent",
            "message:delivered": "sms:delivered",
            "message:failed": "sms:failed",
            "message:cancelled": "sms:cancelled",
        }.get(event_type, event_type)
        accepted_webhook_ids = {
            android_webhook_id(normalized_device_id, event_type),
            android_webhook_id(normalized_device_id, canonical_event_type),
        }
        if not any(
            hmac.compare_digest(webhook_id, expected_id)
            for expected_id in accepted_webhook_ids
        ):
            raise AndroidWebhookError(
                "Android webhook ID does not match the registered device/event",
                http_status=403,
                error_code="ANDROID_WEBHOOK_ID_MISMATCH",
            )

        if not 1 <= len(provider_device_id) <= 21:
            raise AndroidWebhookError(
                "Android provider device id is outside the supported length",
                http_status=400,
                error_code="ANDROID_DEVICE_ID_INVALID",
            )
        if expected_provider_id and not hmac.compare_digest(expected_provider_id, provider_device_id):
            raise AndroidWebhookError(
                "Android provider device identity mismatch",
                http_status=403,
                error_code="ANDROID_DEVICE_ID_MISMATCH",
            )

        # Bind the first authenticated Local API event to one provider device ID.
        # This prevents a second handset sharing the same webhook key from taking over.
        async with SessionLocal() as db:
            async with db.begin():
                bound = await db.execute(
                    text("""
                      UPDATE gateway_devices
                      SET provider_device_id=COALESCE(provider_device_id,:provider_id),
                          updated_at=now()
                      WHERE id=CAST(:device AS uuid)
                        AND (provider_device_id IS NULL OR provider_device_id=:provider_id)
                      RETURNING id
                    """),
                    {
                        "provider_id": provider_device_id,
                        "device": normalized_device_id,
                    },
                )
                if bound.scalar_one_or_none() is None:
                    raise AndroidWebhookError(
                        "Android provider device is already bound to another device identity",
                        http_status=403,
                        error_code="ANDROID_DEVICE_ID_MISMATCH",
                    )

        claim = await self._claim_event(
            device_id=normalized_device_id,
            provider_event_id=provider_event_id,
            event_type=event_type,
        )
        if claim is None:
            return {"accepted": True, "duplicate": True, "event_id": provider_event_id}
        tenant_id, claim_attempt = claim

        try:
            await process_event(tenant_id, normalized_device_id, envelope)
        except AndroidWebhookError as exc:
            await self._finish_event(
                device_id=normalized_device_id,
                provider_event_id=provider_event_id,
                attempt=claim_attempt,
                success=False,
                error_code=exc.error_code,
            )
            raise
        except Exception as exc:
            await self._finish_event(
                device_id=normalized_device_id,
                provider_event_id=provider_event_id,
                attempt=claim_attempt,
                success=False,
                error_code="ANDROID_WEBHOOK_PROCESSING_ERROR",
            )
            raise AndroidWebhookError(
                "Android webhook processing failed",
                http_status=503,
                error_code="ANDROID_WEBHOOK_PROCESSING_ERROR",
            ) from exc

        await self._finish_event(
            device_id=normalized_device_id,
            provider_event_id=provider_event_id,
            attempt=claim_attempt,
            success=True,
            error_code=None,
        )
        return {"accepted": True, "duplicate": False, "event_id": provider_event_id}

    async def _tenant_for_device(self, db: Any, device_id: str) -> str:
        row = (await db.execute(
            text("""
              SELECT tenant_id
              FROM gateway_devices
              WHERE id=CAST(:id AS uuid)
            """),
            {"id": device_id},
        )).scalar_one_or_none()
        if row is None:
            raise LookupError("Android gateway device not found")
        return str(row)

    async def _claim_event(
        self,
        *,
        device_id: str,
        provider_event_id: str,
        event_type: str,
    ) -> tuple[str, int] | None:
        async with SessionLocal() as db:
            async with db.begin():
                device = (await db.execute(
                    text("""
                      SELECT tenant_id,status
                      FROM gateway_devices
                      WHERE id=CAST(:id AS uuid)
                      FOR UPDATE
                    """),
                    {"id": device_id},
                )).mappings().first()
                if device is None:
                    raise AndroidWebhookError(
                        "Android device not found",
                        http_status=404,
                        error_code="ANDROID_DEVICE_NOT_FOUND",
                    )
                if device["status"] in {"DISABLED", "QUARANTINE"}:
                    raise AndroidWebhookError(
                        "Android device is not accepting webhooks",
                        http_status=403,
                        error_code="ANDROID_DEVICE_DISABLED",
                    )
                inserted = await db.execute(
                    text("""
                      INSERT INTO gateway_webhook_events(
                        tenant_id,gateway_device_id,provider_event_id,event_type,
                        processing_status,attempts,processing_started_at
                      )
                      VALUES(
                        CAST(:tenant AS uuid),CAST(:device AS uuid),:event_id,:event,
                        'PROCESSING',1,now()
                      )
                      ON CONFLICT(gateway_device_id,provider_event_id) DO NOTHING
                      RETURNING attempts
                    """),
                    {
                        "tenant": str(device["tenant_id"]),
                        "device": device_id,
                        "event_id": provider_event_id,
                        "event": event_type,
                    },
                )
                inserted_attempt = inserted.scalar_one_or_none()
                if inserted_attempt is not None:
                    return str(device["tenant_id"]), int(inserted_attempt)

                existing = (await db.execute(
                    text("""
                      SELECT id,processing_status,received_at,processing_started_at,attempts
                      FROM gateway_webhook_events
                      WHERE gateway_device_id=CAST(:device AS uuid)
                        AND provider_event_id=:event_id
                      FOR UPDATE
                    """),
                    {"device": device_id, "event_id": provider_event_id},
                )).mappings().first()
                if existing is None:
                    raise AndroidWebhookError(
                        "Android webhook claim could not be resolved",
                        http_status=503,
                        error_code="ANDROID_WEBHOOK_CLAIM_FAILED",
                    )
                if existing["processing_status"] == "PROCESSED":
                    return None
                if (
                    existing["processing_status"] == "PROCESSING"
                    and existing["processing_started_at"] is not None
                    and (time.time() - existing["processing_started_at"].timestamp())
                    < PROCESSING_LEASE_SECONDS
                ):
                    raise AndroidWebhookError(
                        "Android webhook is already being processed",
                        http_status=503,
                        error_code="ANDROID_WEBHOOK_BUSY",
                    )
                result = await db.execute(
                    text("""
                      UPDATE gateway_webhook_events
                      SET processing_status='PROCESSING',
                          attempts=attempts+1,
                          processing_started_at=now(),
                          last_error_code=NULL
                      WHERE id=:id
                      RETURNING attempts
                    """),
                    {"id": existing["id"]},
                )
                reclaimed_attempt = result.scalar_one_or_none()
                if reclaimed_attempt is None:
                    raise AndroidWebhookError(
                        "Android webhook lease could not be reclaimed",
                        http_status=503,
                        error_code="ANDROID_WEBHOOK_CLAIM_FAILED",
                    )
                return str(device["tenant_id"]), int(reclaimed_attempt)

    async def _finish_event(
        self,
        *,
        device_id: str,
        provider_event_id: str,
        attempt: int,
        success: bool,
        error_code: str | None,
    ) -> bool:
        if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1:
            raise ValueError("Webhook processing attempt must be a positive integer")
        async with SessionLocal() as db:
            async with db.begin():
                result = await db.execute(
                    text("""
                      UPDATE gateway_webhook_events
                      SET processing_status=:status,
                          last_error_code=:error,
                          processed_at=CASE WHEN :success THEN now() ELSE processed_at END
                      WHERE gateway_device_id=CAST(:device AS uuid)
                        AND provider_event_id=:event_id
                        AND attempts=:attempt
                        AND processing_status='PROCESSING'
                      RETURNING id
                    """),
                    {
                        "status": "PROCESSED" if success else "FAILED",
                        "error": error_code,
                        "success": success,
                        "device": device_id,
                        "event_id": provider_event_id,
                        "attempt": attempt,
                    },
                )
                return result.scalar_one_or_none() is not None


android_webhook_receiver = AndroidWebhookReceiver()
