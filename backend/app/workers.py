"""Scheduled database maintenance and transactional webhook delivery."""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx
from sqlalchemy import text

from .config import settings
from .db import SessionLocal
from .dlr_state import aggregate_dlr_states
from .security import SecurityError, sign_webhook_payload, validate_webhook_url
from .sms_queue import reconcile_stale_sms_jobs
from .ws_manager import ws_manager

logger = logging.getLogger("gateway.workers")
WEBHOOK_MAX_ATTEMPTS = 10
WEBHOOK_SEND_TIMEOUT_SECONDS = 5.0
WEBHOOK_CLAIM_LEASE_SECONDS = 600


def webhook_retry_delay(attempt: int, *, permanent: bool = False) -> int:
    """Return bounded retry delay; permanent policy failures are parked."""
    if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1:
        raise ValueError("attempt must be a positive integer")
    if permanent or attempt >= WEBHOOK_MAX_ATTEMPTS:
        return 365 * 24 * 60 * 60
    return min(3600, 5 * (2 ** min(attempt - 1, 10)))


async def expire_stale_messages() -> int:
    """Finalize old queued messages and persist matching customer webhooks."""
    async with SessionLocal() as session:
        async with session.begin():
            expired_jobs = await session.execute(
                text("""
                    UPDATE sms_outbound_outbox o
                    SET status = 'UNKNOWN',
                        last_error_code = 'SMS_QUEUE_EXPIRED',
                        completed_at = now(),
                        updated_at = now()
                    FROM sms_messages m
                    WHERE m.id = o.message_id
                      AND o.status IN ('PENDING', 'PUBLISHED')
                      AND m.created_at < now() - INTERVAL '24 hours'
                    RETURNING o.message_id, o.tenant_id, o.webhook_url,
                              CASE
                                  WHEN m.created_at < now() - INTERVAL '72 hours' THEN 'EXPIRED'
                                  ELSE 'UNKNOWN'
                              END AS agg_status
                """)
            )
            for row in expired_jobs.mappings().all():
                if row["webhook_url"]:
                    await session.execute(
                        text("""
                            INSERT INTO webhook_outbox(
                                tenant_id, event_type, destination_url, payload
                            )
                            VALUES(
                                :tenant, 'sms.unknown', :url,
                                CAST(:payload AS jsonb)
                            )
                        """),
                        {
                            "tenant": str(row["tenant_id"]),
                            "url": row["webhook_url"],
                            "payload": json.dumps(
                                {
                                    "message_id": str(row["message_id"]),
                                    "agg_status": row["agg_status"],
                                    "error_code": "SMS_QUEUE_EXPIRED",
                                }
                            ),
                        },
                    )

            result = await session.execute(
                text("""
                    UPDATE sms_messages
                    SET agg_status = CASE
                        WHEN created_at < now() - INTERVAL '72 hours' THEN 'EXPIRED'
                        ELSE 'UNKNOWN'
                    END,
                    finalized_at = now()
                    WHERE agg_status IN ('QUEUED', 'SENT')
                      AND created_at < now() - INTERVAL '24 hours'
                      AND NOT EXISTS (
                          SELECT 1
                          FROM sms_outbound_outbox o
                          WHERE o.message_id = sms_messages.id
                            AND o.status = 'PROCESSING'
                      )
                    RETURNING id, tenant_id, agg_status
                """)
            )
            rows = result.mappings().all()

    for row in rows:
        await ws_manager.publish(
            str(row["tenant_id"]),
            {
                "type": "sms.status",
                "message_id": str(row["id"]),
                "agg_status": row["agg_status"],
                "error_code": "SMS_STATUS_EXPIRED",
            },
        )
    return len(rows)

async def dlr_health_sweeper_once() -> dict[str, int]:
    """Expire missing DLRs, recompute health, and quarantine degraded active DIDs."""
    status_events: list[dict[str, Any]] = []
    quarantined_events: list[dict[str, Any]] = []
    expired_segments = 0

    async with SessionLocal() as session:
        async with session.begin():
            expired_result = await session.execute(
                text("""
                    UPDATE sms_parts_dlr
                    SET dlr_state = 'EXPIRED', done_at = now()
                    WHERE dlr_state = 'ENROUTE'
                      AND submitted_at < now() - make_interval(hours => :hours)
                    RETURNING message_id
                """),
                {"hours": settings.dlr_expiry_hours},
            )
            expired_rows = expired_result.mappings().all()
            expired_segments = len(expired_rows)
            affected_message_ids = sorted(
                {str(row["message_id"]) for row in expired_rows}
            )

            for message_id in affected_message_ids:
                # Match callback lock order: part rows first, then the logical
                # SMS row, then a fresh read of every part state.
                await session.execute(
                    text("""
                        SELECT id FROM sms_messages
                        WHERE id = CAST(:message_id AS uuid)
                        FOR UPDATE
                    """),
                    {"message_id": message_id},
                )
                part_states = (await session.execute(
                    text("""
                        SELECT dlr_state
                        FROM sms_parts_dlr
                        WHERE message_id = CAST(:message_id AS uuid)
                        ORDER BY part_seq
                    """),
                    {"message_id": message_id},
                )).scalars().all()
                aggregate = aggregate_dlr_states(part_states)
                row = (await session.execute(
                    text("""
                        UPDATE sms_messages
                        SET agg_status = :agg_status,
                            finalized_at = CASE
                                WHEN :agg_status IN ('DELIVRD', 'PARTIAL', 'UNDELIV', 'EXPIRED', 'FAILED')
                                THEN COALESCE(finalized_at, now())
                                ELSE finalized_at
                            END
                        WHERE id = CAST(:message_id AS uuid)
                        RETURNING tenant_id, agg_status
                    """),
                    {"message_id": message_id, "agg_status": aggregate},
                )).mappings().one()
                tenant_id = str(row["tenant_id"])
                status_events.append(
                    {
                        "tenant_id": tenant_id,
                        "message_id": message_id,
                        "status": "EXPIRED",
                        "agg_status": row["agg_status"],
                    }
                )
                await session.execute(
                    text("""
                        INSERT INTO webhook_outbox(
                            tenant_id, event_type, destination_url, payload
                        )
                        SELECT o.tenant_id, 'sms.dlr', o.webhook_url,
                               CAST(:payload AS jsonb)
                        FROM sms_outbound_outbox o
                        WHERE o.message_id = CAST(:message_id AS uuid)
                          AND o.webhook_url IS NOT NULL
                    """),
                    {
                        "message_id": message_id,
                        "payload": json.dumps(
                            {
                                "message_id": message_id,
                                "status": row["agg_status"],
                                "dlr_status": "EXPIRED",
                            }
                        ),
                    },
                )

            health_rows = await session.execute(
                text("""
                    SELECT m.number_id, m.tenant_id, np.e164_number, np.status,
                           COUNT(*) AS total,
                           COUNT(*) FILTER (WHERE m.agg_status = 'DELIVRD') AS delivered
                    FROM sms_messages m
                    JOIN number_pool np ON np.id = m.number_id
                    WHERE m.direction = 'MT'
                      AND m.agg_status IN ('DELIVRD', 'UNDELIV', 'EXPIRED', 'PARTIAL', 'FAILED')
                      AND m.created_at > now() - INTERVAL '24 hours'
                    GROUP BY m.number_id, m.tenant_id, np.e164_number, np.status
                    HAVING COUNT(*) >= 20
                """)
            )
            for row in health_rows.mappings().all():
                total = int(row["total"])
                delivered = int(row["delivered"])
                pct = round((delivered / total) * 100.0, 2)
                should_quarantine = (
                    pct < settings.dlr_quarantine_threshold_pct
                    and row["status"] == "ACTIVE"
                )
                await session.execute(
                    text("""
                        UPDATE number_pool
                        SET dlr_health_pct = :pct
                        WHERE id = :number_id
                    """),
                    {"pct": pct, "number_id": row["number_id"]},
                )
                if should_quarantine:
                    quarantined = await session.execute(
                        text("""
                            UPDATE number_pool
                            SET status = 'QUARANTINE'
                            WHERE id = :number_id AND status = 'ACTIVE'
                            RETURNING id
                        """),
                        {"number_id": row["number_id"]},
                    )
                    if quarantined.scalar_one_or_none() is not None:
                        quarantined_events.append(
                            {
                                "tenant_id": str(row["tenant_id"]),
                                "number_id": str(row["number_id"]),
                                "e164": row["e164_number"],
                                "dlr_health_pct": pct,
                            }
                        )

    for event in status_events:
        tenant_id = event.pop("tenant_id")
        await ws_manager.publish(tenant_id, {"type": "sms.dlr", **event})
    for event in quarantined_events:
        tenant_id = event.pop("tenant_id")
        await ws_manager.publish(
            tenant_id,
            {"type": "number.quarantined", **event},
        )

    return {
        "expired_segments": expired_segments,
        "updated_messages": len(status_events),
        "quarantined_numbers": len(quarantined_events),
    }


async def reconcile_stale_voice_originations() -> int:
    """Mark old unconfirmed originate requests UNKNOWN without claiming a SIP failure."""
    async with SessionLocal() as session:
        async with session.begin():
            result = await session.execute(
                text("""
                    UPDATE voice_cdrs
                    SET origination_status = 'UNKNOWN'
                    WHERE origination_status = 'ORIGINATING'
                      AND started_at < now() - INTERVAL '5 minutes'
                    RETURNING call_uuid, tenant_id
                """)
            )
            rows = result.mappings().all()

    for row in rows:
        await ws_manager.publish(
            str(row["tenant_id"]),
            {
                "type": "call.status",
                "call_uuid": str(row["call_uuid"]),
                "origination_status": "UNKNOWN",
                "error_code": "ORIGINATION_CONFIRMATION_TIMEOUT",
            },
        )
    return len(rows)


async def run_dlr_health_and_expiry_sweeper(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            result = await dlr_health_sweeper_once()
            stale_count = await reconcile_stale_sms_jobs()
            stale_voice_count = await reconcile_stale_voice_originations()
            if any(result.values()) or stale_count or stale_voice_count:
                logger.info(
                    "maintenance_sweeper_completed expired_segments=%s updated_messages=%s quarantined=%s stale_sms_jobs=%s stale_voice_calls=%s",
                    result["expired_segments"],
                    result["updated_messages"],
                    result["quarantined_numbers"],
                    stale_count,
                    stale_voice_count,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "dlr_sweeper_failed error_type=%s",
                type(exc).__name__,
            )
        try:
            await asyncio.wait_for(stop.wait(), timeout=60.0)
        except asyncio.TimeoutError:
            continue


async def _claim_webhook_event() -> dict[str, Any] | None:
    async with SessionLocal() as session:
        async with session.begin():
            result = await session.execute(
                text("""
                    SELECT id, tenant_id, event_type, destination_url, payload, attempts
                    FROM webhook_outbox
                    WHERE delivered_at IS NULL
                      AND attempts < :max_attempts
                      AND next_attempt_at <= now()
                    ORDER BY next_attempt_at, created_at
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                """),
                {"max_attempts": WEBHOOK_MAX_ATTEMPTS},
            )
            row = result.mappings().first()
            if row is None:
                return None

            attempt = int(row["attempts"]) + 1
            await session.execute(
                text("""
                    UPDATE webhook_outbox
                    SET attempts = :attempt,
                        next_attempt_at = now() + make_interval(secs => :lease)
                    WHERE id = :id
                """),
                {
                    "attempt": attempt,
                    "lease": WEBHOOK_CLAIM_LEASE_SECONDS,
                    "id": row["id"],
                },
            )
            data = dict(row)
            data["attempts"] = attempt
            return data


async def _deliver_webhook(event: dict[str, Any]) -> None:
    url = event["destination_url"]
    # Re-check DNS/IP policy immediately before delivery, not only when the
    # originating API request was accepted.
    await asyncio.to_thread(validate_webhook_url, url)

    payload = {
        "event": event["event_type"],
        "data": event["payload"],
    }
    signature = sign_webhook_payload(payload)
    headers = {
        "X-Telco-Signature": f"sha256={signature}",
        "X-Telco-Webhook-ID": str(event["id"]),
    }
    async with httpx.AsyncClient(
        timeout=WEBHOOK_SEND_TIMEOUT_SECONDS,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        response = await client.post(url, json=payload, headers=headers)
    if not 200 <= response.status_code < 300:
        raise RuntimeError("Webhook receiver returned a non-success status")


async def _complete_webhook_delivery(event_id: str) -> None:
    async with SessionLocal() as session:
        async with session.begin():
            await session.execute(
                text("""
                    UPDATE webhook_outbox
                    SET delivered_at = now(), last_error = NULL
                    WHERE id = CAST(:id AS uuid)
                """),
                {"id": event_id},
            )


async def _schedule_webhook_retry(event: dict[str, Any], error: Exception) -> None:
    attempt = int(event["attempts"])
    permanent = isinstance(error, SecurityError)
    delay_seconds = webhook_retry_delay(attempt, permanent=permanent)
    error_code = type(error).__name__[:64]
    async with SessionLocal() as session:
        async with session.begin():
            await session.execute(
                text("""
                    UPDATE webhook_outbox
                    SET last_error = :error_code,
                        attempts = CASE WHEN :permanent THEN :max_attempts ELSE attempts END,
                        next_attempt_at = now() + make_interval(secs => :delay)
                    WHERE id = CAST(:id AS uuid)
                      AND delivered_at IS NULL
                """),
                {
                    "error_code": error_code,
                    "delay": delay_seconds,
                    "permanent": permanent,
                    "max_attempts": WEBHOOK_MAX_ATTEMPTS,
                    "id": str(event["id"]),
                },
            )
    logger.warning(
        "webhook_delivery_failed event_id=%s attempt=%s error_type=%s",
        str(event["id"]),
        attempt,
        error_code,
    )


async def run_webhook_outbox_worker(stop: asyncio.Event) -> None:
    """Deliver persisted webhook events with bounded retries and redacted logs."""
    while not stop.is_set():
        try:
            event = await _claim_webhook_event()
            if event is None:
                await asyncio.wait_for(stop.wait(), timeout=1.0)
                continue
            try:
                await _deliver_webhook(event)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await _schedule_webhook_retry(event, exc)
            else:
                await _complete_webhook_delivery(str(event["id"]))
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            continue
        except Exception as exc:
            logger.warning(
                "webhook_outbox_worker_failed error_type=%s",
                type(exc).__name__,
            )
            try:
                await asyncio.wait_for(stop.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                continue


async def expiry_loop(stop: asyncio.Event) -> None:
    """Retain the existing stale-message sweeper using the shared SQLAlchemy engine."""
    while not stop.is_set():
        try:
            count = await expire_stale_messages()
            if count:
                logger.warning("stale_sms_finalized count=%s", count)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "stale_sms_worker_failed error_type=%s",
                type(exc).__name__,
            )
        try:
            await asyncio.wait_for(stop.wait(), timeout=300.0)
        except asyncio.TimeoutError:
            continue
