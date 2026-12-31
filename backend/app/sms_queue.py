"""Reliable asynchronous SMS submission through RabbitMQ and PostgreSQL outbox."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from contextlib import suppress
from typing import Any

import aio_pika
from sqlalchemy import text

from .config import settings
from .db import SessionLocal
from .jasmin_client import JasminClient, JasminError
from .android_gateway import AndroidGatewayError
from .sms_transport_router import sms_transport_router
from .sms_utils import normalize_smsc_id
from .transport_catalog import TransportConfigurationError, TransportKey, normalize_sms_transport
from .ws_manager import ws_manager

logger = logging.getLogger("gateway.sms_queue")

SMS_QUEUE_NAME = "sms.outbound"
SMS_DLQ_NAME = "sms.outbound.dlq"
PUBLISH_BATCH_SIZE = 50
PUBLISH_INTERVAL_SECONDS = 1.0
PUBLISH_CONFIRM_TIMEOUT_SECONDS = 10.0
CONSUMER_PREFETCH = 20


class QueueBroker:
    """Owns robust publisher/consumer channels and durable SMS queues."""

    def __init__(self) -> None:
        self.connection: Any | None = None
        self.publisher_channel: Any | None = None
        self.consumer_channel: Any | None = None
        self._connect_lock = asyncio.Lock()

    async def connect(self) -> None:
        async with self._connect_lock:
            if (
                self.connection is not None
                and not self.connection.is_closed
                and self.publisher_channel is not None
                and not self.publisher_channel.is_closed
                and self.consumer_channel is not None
                and not self.consumer_channel.is_closed
            ):
                return

            await self.close()
            self.connection = await aio_pika.connect_robust(
                settings.rabbitmq_url,
                timeout=5,
            )
            self.publisher_channel = await self.connection.channel(
                publisher_confirms=True,
                on_return_raises=True,
            )
            self.consumer_channel = await self.connection.channel()
            await self.consumer_channel.set_qos(prefetch_count=CONSUMER_PREFETCH)

            for channel in (self.publisher_channel, self.consumer_channel):
                await channel.declare_queue(SMS_DLQ_NAME, durable=True)
                await channel.declare_queue(
                    SMS_QUEUE_NAME,
                    durable=True,
                    arguments={
                        "x-dead-letter-exchange": "",
                        "x-dead-letter-routing-key": SMS_DLQ_NAME,
                    },
                )

    async def publish_sms_job(self, message_id: str) -> None:
        try:
            canonical_id = str(uuid.UUID(message_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("Invalid SMS message UUID") from exc
        if canonical_id != message_id:
            raise ValueError("SMS message UUID must be canonical")

        await self.connect()
        if self.publisher_channel is None or self.publisher_channel.is_closed:
            raise RuntimeError("RabbitMQ publisher channel is unavailable")

        payload = json.dumps(
            {"message_id": canonical_id},
            separators=(",", ":"),
        ).encode("utf-8")
        message = aio_pika.Message(
            body=payload,
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=canonical_id,
            correlation_id=canonical_id,
        )
        # Publisher confirms are enabled on this channel. The outbox row is
        # marked PUBLISHED only after the broker confirms this persistent job.
        await asyncio.wait_for(
            self.publisher_channel.default_exchange.publish(
                message,
                routing_key=SMS_QUEUE_NAME,
                mandatory=True,
            ),
            timeout=PUBLISH_CONFIRM_TIMEOUT_SECONDS,
        )

    async def close(self) -> None:
        connection, self.connection = self.connection, None
        self.publisher_channel = None
        self.consumer_channel = None
        if connection is not None and not connection.is_closed:
            await connection.close()


queue_broker = QueueBroker()


def parse_sms_job(body: bytes) -> str:
    """Accept only a small, canonical message-reference envelope."""
    if not isinstance(body, bytes) or not 1 <= len(body) <= 1024:
        raise ValueError("Invalid SMS queue message size")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Malformed SMS queue message") from exc
    if not isinstance(payload, dict) or set(payload) != {"message_id"}:
        raise ValueError("Unexpected SMS queue message fields")
    if not isinstance(payload["message_id"], str):
        raise ValueError("SMS queue message_id must be a string")
    try:
        message_id = str(uuid.UUID(payload["message_id"]))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid SMS queue message UUID") from exc
    if message_id != payload["message_id"]:
        raise ValueError("SMS queue UUID must be canonical")
    return message_id


def classify_jasmin_failure(error: JasminError) -> tuple[str, str]:
    """Never retry an ambiguous provider outcome: doing so could duplicate SMS."""
    message = str(error).lower()
    if "rejected sms submission" in message:
        return "FAILED", "JASMIN_REJECTED"
    status_match = re.search(r"\bstatus\s+(\d{3})\b", message)
    if status_match:
        status_code = int(status_match.group(1))
        if 400 <= status_code < 500:
            return "FAILED", "JASMIN_HTTP_REJECTED"
    if any(
        token in message
        for token in (
            "timed out",
            "transport failed",
            "result may be uncertain",
            "uncertain number of correlation ids",
            "did not contain a valid message identifier",
            "invalid message identifier",
            "oversized response",
        )
    ):
        return "UNKNOWN", "JASMIN_RESULT_UNCERTAIN"
    return "UNKNOWN", "JASMIN_RESULT_UNCERTAIN"


async def publish_pending_sms_jobs(stop: asyncio.Event) -> None:
    """Publish pending outbox rows; PostgreSQL row locks close the publish race."""
    while not stop.is_set():
        published = 0
        try:
            await queue_broker.connect()
            async with SessionLocal() as session:
                async with session.begin():
                    result = await session.execute(
                        text("""
                            SELECT message_id
                            FROM sms_outbound_outbox
                            WHERE status = 'PENDING'
                              AND EXISTS (
                                  SELECT 1 FROM sms_messages m
                                  WHERE m.id = sms_outbound_outbox.message_id
                                    AND m.agg_status = 'QUEUED'
                              )
                            ORDER BY created_at, message_id
                            LIMIT :batch_size
                            FOR UPDATE SKIP LOCKED
                        """),
                        {"batch_size": PUBLISH_BATCH_SIZE},
                    )
                    rows = result.mappings().all()
                    for row in rows:
                        message_id = str(row["message_id"])
                        await queue_broker.publish_sms_job(message_id)
                        await session.execute(
                            text("""
                                UPDATE sms_outbound_outbox
                                SET status = 'PUBLISHED',
                                    published_at = now(),
                                    updated_at = now()
                                WHERE message_id = :message_id
                                  AND status = 'PENDING'
                            """),
                            {"message_id": message_id},
                        )
                        published += 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "sms_outbox_publish_failed error_type=%s",
                type(exc).__name__,
            )

        delay = 0.05 if published else PUBLISH_INTERVAL_SECONDS
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass


async def _claim_sms_job(message_id: str) -> dict[str, Any] | None:
    """Persist PROCESSING before calling Jasmin to prevent automatic resubmission."""
    async with SessionLocal() as session:
        async with session.begin():
            result = await session.execute(
                text("""
                    SELECT o.status, o.webhook_url, o.tenant_id,
                           m.remote_e164, m.body, m.encoding, m.parts_count,
                           m.number_id, n.e164_number AS source_e164,
                           n.carrier_id,n.sms_transport,n.gateway_sim_id,
                           s.gateway_device_id,s.sim_number
                    FROM sms_outbound_outbox o
                    JOIN sms_messages m ON m.id = o.message_id
                    JOIN number_pool n ON n.id = m.number_id
                    LEFT JOIN gateway_sims s ON s.id=n.gateway_sim_id
                    WHERE o.message_id = CAST(:message_id AS uuid)
                      AND m.agg_status = 'QUEUED'
                    FOR UPDATE OF o
                """),
                {"message_id": message_id},
            )
            row = result.mappings().first()
            if row is None:
                logger.error("sms_queue_orphan_job message_id=%s", message_id)
                return None
            if row["status"] not in {"PENDING", "PUBLISHED"}:
                return None

            await session.execute(
                text("""
                    UPDATE sms_outbound_outbox
                    SET status = 'PROCESSING',
                        attempts = attempts + 1,
                        processing_started_at = now(),
                        updated_at = now(),
                        last_error_code = NULL
                    WHERE message_id = CAST(:message_id AS uuid)
                """),
                {"message_id": message_id},
            )
            return dict(row)


async def _insert_webhook_event(
    session: Any,
    *,
    tenant_id: str,
    webhook_url: str | None,
    event_type: str,
    data: dict[str, Any],
) -> None:
    if not webhook_url:
        return
    await session.execute(
        text("""
            INSERT INTO webhook_outbox(tenant_id, event_type, destination_url, payload)
            VALUES(:tenant, :event_type, :url, CAST(:payload AS jsonb))
        """),
        {
            "tenant": tenant_id,
            "event_type": event_type,
            "url": webhook_url,
            "payload": json.dumps(data, ensure_ascii=False),
        },
    )


async def _finish_sms_failure(
    message_id: str,
    job: dict[str, Any],
    state: str,
    error_code: str,
) -> None:
    payload = {
        "message_id": message_id,
        "agg_status": state,
        "error_code": error_code,
    }
    async with SessionLocal() as session:
        async with session.begin():
            await session.execute(
                text("""
                    UPDATE sms_messages
                    SET agg_status = :state, finalized_at = now()
                    WHERE id = CAST(:message_id AS uuid)
                      AND agg_status IN ('QUEUED', 'UNKNOWN')
                """),
                {"message_id": message_id, "state": state},
            )
            await session.execute(
                text("""
                    UPDATE sms_outbound_outbox
                    SET status = :state,
                        last_error_code = :error_code,
                        completed_at = now(),
                        updated_at = now()
                    WHERE message_id = CAST(:message_id AS uuid)
                      AND status = 'PROCESSING'
                """),
                {
                    "message_id": message_id,
                    "state": state,
                    "error_code": error_code,
                },
            )
            await _insert_webhook_event(
                session,
                tenant_id=str(job["tenant_id"]),
                webhook_url=job["webhook_url"],
                event_type="sms.failed" if state == "FAILED" else "sms.unknown",
                data=payload,
            )

    await ws_manager.publish(
        str(job["tenant_id"]),
        {"type": "sms.status", **payload},
    )


async def _submit_claimed_sms(message_id: str, job: dict[str, Any]) -> None:
    try:
        transport = normalize_sms_transport(job.get("sms_transport"))
    except TransportConfigurationError as exc:
        await _finish_sms_failure(message_id, job, "FAILED", "SMS_TRANSPORT_NOT_CONFIGURED")
        logger.error("sms_transport_not_configured message_id=%s error=%s", message_id, str(exc))
        return

    if transport not in {TransportKey.ANDROID, TransportKey.JASMIN}:
        await _finish_sms_failure(message_id, job, "FAILED", "SMS_TRANSPORT_NOT_RUNTIME")
        logger.error(
            "sms_transport_not_runtime message_id=%s transport=%s",
            message_id,
            transport.value,
        )
        return

    if transport is TransportKey.ANDROID:
        try:
            submission = await sms_transport_router.submit_android_sms(
                job,
                message_id=message_id,
            )
        except AndroidGatewayError as exc:
            state = "UNKNOWN" if exc.uncertain else "FAILED"
            logger.warning(
                "android_sms_submission_failed message_id=%s state=%s error_code=%s",
                message_id,
                state,
                exc.error_code,
            )
            await _finish_sms_failure(message_id, job, state, exc.error_code)
            return
        except LookupError:
            await _finish_sms_failure(
                message_id,
                job,
                "FAILED",
                "ANDROID_SIM_NOT_ELIGIBLE",
            )
            return
        except Exception as exc:
            logger.error(
                "android_sms_submission_unexpected message_id=%s error_type=%s",
                message_id,
                type(exc).__name__,
            )
            await _finish_sms_failure(
                message_id,
                job,
                "UNKNOWN",
                "ANDROID_RESULT_UNCERTAIN",
            )
            return

        response = {
            "message_id": message_id,
            "agg_status": "ENROUTE",
            "provider_message_id": submission.provider_message_id,
            "transport": "ANDROID",
        }
        async with SessionLocal() as session:
            async with session.begin():
                await session.execute(
                    text("""
                        UPDATE sms_messages
                        SET agg_status=CASE
                              WHEN agg_status='QUEUED' THEN 'ENROUTE'
                              ELSE agg_status
                            END,
                            provider_message_id=COALESCE(provider_message_id,:provider_id)
                        WHERE id=CAST(:message_id AS uuid)
                    """),
                    {
                        "message_id": message_id,
                        "provider_id": submission.provider_message_id,
                    },
                )
                await session.execute(
                    text("""
                        UPDATE sms_outbound_outbox
                        SET status='SUBMITTED',
                            completed_at=now(),
                            updated_at=now(),
                            last_error_code=NULL
                        WHERE message_id=CAST(:message_id AS uuid)
                          AND status='PROCESSING'
                    """),
                    {"message_id": message_id},
                )
                await _insert_webhook_event(
                    session,
                    tenant_id=str(job["tenant_id"]),
                    webhook_url=job["webhook_url"],
                    event_type="sms.accepted",
                    data=response,
                )

        await ws_manager.publish(
            str(job["tenant_id"]),
            {"type": "sms.status", **response},
        )
        return

    client = JasminClient()
    coding_by_encoding = {"GSM7": 0, "UCS2": 8}
    coding = coding_by_encoding.get(job["encoding"])
    if coding is None:
        await _finish_sms_failure(message_id, job, "FAILED", "UNSUPPORTED_ENCODING")
        return

    try:
        provider_ids = await client.send_sms(
            to=job["remote_e164"],
            source=job["source_e164"],
            body=job["body"],
            parts_count=int(job["parts_count"]),
            coding=coding,
            message_uuid=message_id,
        )
        if len(provider_ids) != 1:
            # The provider may already have accepted the request. Do not retry
            # when correlation cannot be recorded unambiguously.
            raise JasminError("Jasmin returned an uncertain number of correlation IDs")
        provider_id = normalize_smsc_id(provider_ids[0])
    except JasminError as exc:
        state, error_code = classify_jasmin_failure(exc)
        logger.warning(
            "sms_provider_submission_failed message_id=%s state=%s error_type=%s",
            message_id,
            state,
            type(exc).__name__,
        )
        await _finish_sms_failure(message_id, job, state, error_code)
        return
    except Exception as exc:
        logger.error(
            "sms_provider_submission_unexpected message_id=%s error_type=%s",
            message_id,
            type(exc).__name__,
        )
        await _finish_sms_failure(
            message_id,
            job,
            "UNKNOWN",
            "INTERNAL_RESULT_UNCERTAIN",
        )
        return

    response = {
        "message_id": message_id,
        "agg_status": "ENROUTE",
        "provider_message_id": provider_ids[0],
    }
    async with SessionLocal() as session:
        async with session.begin():
            await session.execute(
                text("""
                    INSERT INTO sms_parts_dlr(
                        message_id, part_seq, carrier_id, jasmin_msg_id,
                        smsc_msg_id, dlr_state
                    )
                    VALUES(
                        CAST(:message_id AS uuid), 1, :carrier_id, :jasmin_id,
                        NULL, 'ENROUTE'
                    )
                    ON CONFLICT (message_id, part_seq) DO NOTHING
                """),
                {
                    "message_id": message_id,
                    "carrier_id": job["carrier_id"],
                    "jasmin_id": provider_id,
                },
            )
            await session.execute(
                text("""
                    UPDATE sms_messages
                    SET agg_status = 'ENROUTE',
                        provider_message_id = :provider_id
                    WHERE id = CAST(:message_id AS uuid)
                      AND agg_status = 'QUEUED'
                """),
                {"message_id": message_id, "provider_id": provider_ids[0]},
            )
            await session.execute(
                text("""
                    UPDATE sms_outbound_outbox
                    SET status = 'SUBMITTED',
                        completed_at = now(),
                        updated_at = now(),
                        last_error_code = NULL
                    WHERE message_id = CAST(:message_id AS uuid)
                      AND status = 'PROCESSING'
                """),
                {"message_id": message_id},
            )
            await _insert_webhook_event(
                session,
                tenant_id=str(job["tenant_id"]),
                webhook_url=job["webhook_url"],
                event_type="sms.accepted",
                data=response,
            )

    await ws_manager.publish(
        str(job["tenant_id"]),
        {"type": "sms.status", **response},
    )


async def process_sms_job(message_id: str) -> None:
    job = await _claim_sms_job(message_id)
    if job is None:
        return
    await _submit_claimed_sms(message_id, job)


async def run_sms_outbound_worker(stop: asyncio.Event) -> None:
    """Consume durable SMS jobs; malformed envelopes go to DLQ, transient errors requeue."""
    while not stop.is_set():
        try:
            await queue_broker.connect()
            channel = queue_broker.consumer_channel
            if channel is None or channel.is_closed:
                raise RuntimeError("RabbitMQ consumer channel is unavailable")
            queue = await channel.get_queue(SMS_QUEUE_NAME)
            async with queue.iterator() as iterator:
                async for message in iterator:
                    if stop.is_set():
                        break
                    try:
                        message_id = parse_sms_job(message.body)
                    except ValueError as exc:
                        logger.warning(
                            "sms_queue_invalid_message error_type=%s",
                            type(exc).__name__,
                        )
                        await message.reject(requeue=False)
                        continue

                    try:
                        await process_sms_job(message_id)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        # If the DB claim did not commit, redelivery can safely
                        # claim the PUBLISHED row. If it did commit, PROCESSING
                        # prevents a second provider submission.
                        logger.warning(
                            "sms_queue_job_processing_failed message_id=%s error_type=%s",
                            message_id,
                            type(exc).__name__,
                        )
                        await message.nack(requeue=True)
                        try:
                            await asyncio.wait_for(stop.wait(), timeout=2.0)
                        except asyncio.TimeoutError:
                            pass
                    else:
                        await message.ack()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "sms_queue_consumer_failed error_type=%s",
                type(exc).__name__,
            )
            try:
                await asyncio.wait_for(stop.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                continue

async def reconcile_stale_sms_jobs() -> int:
    """Fail closed on jobs stuck before enqueue or after a possibly accepted send."""
    async with SessionLocal() as session:
        async with session.begin():
            blocked = await session.execute(
                text("""
                    UPDATE sms_outbound_outbox
                    SET status = 'UNKNOWN',
                        last_error_code = 'OUTBOX_ACTIVATION_TIMEOUT',
                        completed_at = now(),
                        updated_at = now()
                    WHERE status = 'BLOCKED'
                      AND created_at < now() - INTERVAL '5 minutes'
                    RETURNING message_id, tenant_id, idempotency_key, webhook_url, last_error_code
                """)
            )
            rows = blocked.mappings().all()
            processing = await session.execute(
                text("""
                    UPDATE sms_outbound_outbox
                    SET status = 'UNKNOWN',
                        last_error_code = 'WORKER_LEASE_EXPIRED',
                        completed_at = now(),
                        updated_at = now()
                    WHERE status = 'PROCESSING'
                      AND processing_started_at < now() - INTERVAL '10 minutes'
                    RETURNING message_id, tenant_id, idempotency_key, webhook_url, last_error_code
                """)
            )
            rows.extend(processing.mappings().all())
            for row in rows:
                message_id = str(row["message_id"])
                event = {
                    "message_id": message_id,
                    "agg_status": "UNKNOWN",
                    "error_code": (
                        "OUTBOX_ACTIVATION_TIMEOUT"
                        if row["last_error_code"] == "OUTBOX_ACTIVATION_TIMEOUT"
                        else "WORKER_LEASE_EXPIRED"
                    ),
                }
                await session.execute(
                    text("""
                        UPDATE sms_messages
                        SET agg_status = 'UNKNOWN', finalized_at = now()
                        WHERE id = CAST(:message_id AS uuid)
                          AND agg_status IN ('QUEUED', 'ENROUTE')
                    """),
                    {"message_id": message_id},
                )
                await session.execute(
                    text("""
                        UPDATE api_idempotency
                        SET status = 'FAILED'
                        WHERE tenant_id = CAST(:tenant_id AS uuid)
                          AND idempotency_key = :idempotency_key
                          AND status = 'IN_PROGRESS'
                    """),
                    {
                        "tenant_id": str(row["tenant_id"]),
                        "idempotency_key": row["idempotency_key"],
                    },
                )
                await _insert_webhook_event(
                    session,
                    tenant_id=str(row["tenant_id"]),
                    webhook_url=row["webhook_url"],
                    event_type="sms.unknown",
                    data=event,
                )
    for row in rows:
        await ws_manager.publish(
            str(row["tenant_id"]),
            {
                "type": "sms.status",
                "message_id": str(row["message_id"]),
                "agg_status": "UNKNOWN",
                "error_code": row["last_error_code"],
            },
        )
    return len(rows)
