"""Real-PostgreSQL integration tests for Android webhook concurrency and SMS lifecycle.

Run only against a disposable database initialized from db/init.sql:
TEST_DATABASE_URL=postgresql+asyncpg://.../sms_gateway_test pytest -m postgres_e2e -q
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import time
import uuid
from types import SimpleNamespace
from urllib.parse import urlsplit

from pydantic import SecretStr

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.android_webhook_receiver import AndroidWebhookError, AndroidWebhookReceiver
from app.android_gateway import android_webhook_id

TEST_WEBHOOK_SIGNING_KEY = "postgres-e2e-signing-key-with-32-bytes-minimum"


pytestmark = pytest.mark.postgres_e2e


@pytest_asyncio.fixture
async def pg(monkeypatch):
    database_url = os.getenv("TEST_DATABASE_URL", "").strip()
    if not database_url:
        pytest.skip("Set TEST_DATABASE_URL to an isolated PostgreSQL test database")
    if not database_url.startswith("postgresql+asyncpg://"):
        pytest.fail("TEST_DATABASE_URL must use postgresql+asyncpg")
    parsed_database_url = urlsplit(database_url)
    database_name = parsed_database_url.path.lstrip("/")
    if (
        parsed_database_url.hostname not in {"127.0.0.1", "localhost"}
        or parsed_database_url.port != 55432
        or database_name != "sms_gateway_test"
        or parsed_database_url.username != "sms_gateway_test"
        or parsed_database_url.password != "sms_gateway_test_only"
        or parsed_database_url.query
        or parsed_database_url.fragment
    ):
        pytest.fail(
            "PostgreSQL E2E tests require the dedicated disposable loopback "
            "database sms_gateway_test on port 55432 with the test-only "
            "sms_gateway_test credentials from docker-compose.integration.yml"
        )

    engine = create_async_engine(database_url, pool_size=8, max_overflow=8)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.android_webhook_receiver.SessionLocal", sessions)
    monkeypatch.setattr("app.main.SessionLocal", sessions)
    monkeypatch.setattr("app.sms_queue.SessionLocal", sessions)

    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        yield sessions
    finally:
        await engine.dispose()


async def _seed_android_gateway(sessions, monkeypatch):
    from app.gateway_crypto import encrypt_device_secret, settings as gateway_settings

    encryption_key = base64.urlsafe_b64encode(b"e" * 32).decode("ascii")
    monkeypatch.setattr(
        gateway_settings,
        "android_gateway_credentials_encryption_key",
        SecretStr(encryption_key),
    )
    tenant_id = str(uuid.uuid4())
    device_id = str(uuid.uuid4())
    sim_id = str(uuid.uuid4())
    number_id = str(uuid.uuid4())
    msisdn = "+48" + str(100_000_000 + uuid.uuid4().int % 900_000_000)
    async with sessions() as db:
        async with db.begin():
            await db.execute(
                text("INSERT INTO tenants(id,name,status) VALUES(CAST(:id AS uuid),'postgres-e2e','ACTIVE')"),
                {"id": tenant_id},
            )
            await db.execute(text("""
                INSERT INTO gateway_devices(
                    id,tenant_id,display_name,api_mode,api_base_url,auth_username,
                    auth_password_ciphertext,webhook_signing_key_ciphertext,
                    provider_device_id,status
                ) VALUES(
                    CAST(:id AS uuid),CAST(:tenant AS uuid),'E2E handset','LOCAL',
                    'https://127.0.0.1:8080','e2e-user',:password,:signing,
                    'provider-e2e','ONLINE'
                )
            """), {
                "id": device_id, "tenant": tenant_id,
                "password": encrypt_device_secret(
                    "postgres-e2e-basic-auth-password",
                    context=f"gateway:{tenant_id}:{device_id}:basic-auth",
                ),
                "signing": encrypt_device_secret(
                    TEST_WEBHOOK_SIGNING_KEY,
                    context=f"gateway:{tenant_id}:{device_id}:webhook-hmac",
                ),
            })
            await db.execute(text("""
                INSERT INTO gateway_sims(
                    id,tenant_id,gateway_device_id,sim_number,slot_index,
                    phone_number,carrier_name,status,sms_cost_micropln
                ) VALUES(
                    CAST(:id AS uuid),CAST(:tenant AS uuid),CAST(:device AS uuid),
                    1,0,:msisdn,'E2E carrier','ACTIVE',150000
                )
            """), {
                "id": sim_id, "tenant": tenant_id,
                "device": device_id, "msisdn": msisdn,
            })
            await db.execute(text("""
                INSERT INTO number_pool(
                    id,tenant_id,e164_number,carrier_id,capabilities,status,
                    verified_at,sms_transport,gateway_sim_id
                ) VALUES(
                    CAST(:id AS uuid),CAST(:tenant AS uuid),:msisdn,
                    'android-sim',
                    '{"sms_mo":true,"sms_mt":true,"voice_out":false,"voice_in":false}'::jsonb,
                    'ACTIVE',now(),'ANDROID',CAST(:sim AS uuid)
                )
            """), {
                "id": number_id, "tenant": tenant_id,
                "sim": sim_id, "msisdn": msisdn,
            })
    return {
        "tenant_id": tenant_id,
        "device_id": device_id,
        "sim_id": sim_id,
        "number_id": number_id,
        "msisdn": msisdn,
    }


@pytest.mark.asyncio
async def test_postgres_concurrent_webhook_claim_and_attempt_fencing(pg, monkeypatch):
    seeded = await _seed_android_gateway(pg, monkeypatch)
    receiver = AndroidWebhookReceiver()
    event_id = "concurrent-" + str(uuid.uuid4())
    results = await asyncio.wait_for(
        asyncio.gather(
            receiver._claim_event(
                device_id=seeded["device_id"],
                provider_event_id=event_id,
                event_type="sms:received",
            ),
            receiver._claim_event(
                device_id=seeded["device_id"],
                provider_event_id=event_id,
                event_type="sms:received",
            ),
            return_exceptions=True,
        ),
        timeout=15,
    )
    claims = [item for item in results if isinstance(item, tuple)]
    errors = [item for item in results if isinstance(item, AndroidWebhookError)]
    assert len(claims) == 1
    assert claims[0][1] == 1
    assert len(errors) == 1
    assert errors[0].error_code == "ANDROID_WEBHOOK_BUSY"

    async with pg() as db:
        async with db.begin():
            await db.execute(text("""
                UPDATE gateway_webhook_events
                SET processing_started_at=now()-interval '10 minutes'
                WHERE gateway_device_id=CAST(:device AS uuid)
                  AND provider_event_id=:event
            """), {"device": seeded["device_id"], "event": event_id})

    reclaimed = await receiver._claim_event(
        device_id=seeded["device_id"],
        provider_event_id=event_id,
        event_type="sms:received",
    )
    assert reclaimed == (seeded["tenant_id"], 2)

    stale_finish = await receiver._finish_event(
        device_id=seeded["device_id"], provider_event_id=event_id,
        attempt=1, success=False, error_code="STALE_WORKER",
    )
    assert stale_finish is False
    current_finish = await receiver._finish_event(
        device_id=seeded["device_id"], provider_event_id=event_id,
        attempt=2, success=True, error_code=None,
    )
    assert current_finish is True

    async with pg() as db:
        row = (await db.execute(text("""
            SELECT processing_status,attempts,last_error_code
            FROM gateway_webhook_events
            WHERE gateway_device_id=CAST(:device AS uuid) AND provider_event_id=:event
        """), {"device": seeded["device_id"], "event": event_id})).mappings().one()
    assert row["processing_status"] == "PROCESSED"
    assert row["attempts"] == 2
    assert row["last_error_code"] is None


@pytest.mark.asyncio
async def test_postgres_android_mo_to_mt_submission_and_final_dlr(pg, monkeypatch):
    from app import main, sms_queue

    seeded = await _seed_android_gateway(pg, monkeypatch)
    monkeypatch.setattr(main, "publish_ws_best_effort", _noop)
    monkeypatch.setattr(sms_queue.ws_manager, "publish", _noop)

    async def fake_android_submit(job, *, message_id):
        return SimpleNamespace(provider_message_id="provider-" + message_id)

    monkeypatch.setattr(
        sms_queue.sms_transport_router, "submit_android_sms", fake_android_submit
    )

    mt_message_id = str(uuid.uuid4())
    idempotency_key = "postgres-e2e-" + str(uuid.uuid4())
    # Exercise the authenticated webhook receiver, signature verification,
    # inbox claim/finalization, and the production MO event processor.
    receiver = AndroidWebhookReceiver()
    mo_webhook = await _deliver_signed_android_event(
        receiver,
        seeded,
        main._process_android_gateway_event,
        "sms:received",
        {
            "sender": "+48500999888",
            "recipient": seeded["msisdn"],
            "message": {"text": "Czy otrzymam potwierdzenie?"},
            "simNumber": 1,
        },
    )

    async with pg() as db:
        mo = (await db.execute(text("""
            SELECT id,thread_id,direction,body,agg_status,gateway_event_id
            FROM sms_messages
            WHERE tenant_id=CAST(:tenant AS uuid) AND direction='MO'
              AND gateway_event_id=:event_id
        """), {
            "tenant": seeded["tenant_id"],
            "event_id": mo_webhook["event_id"],
        })).mappings().one()
    assert mo["direction"] == "MO"
    assert mo["body"] == "Czy otrzymam potwierdzenie?"
    assert mo["agg_status"] == "RECEIVED"

    # Create a real queued MT row and outbox record; execute the production worker
    # claim/submission path with only the external handset transport simulated.
    async with pg() as db:
        async with db.begin():
            await db.execute(text("""
                INSERT INTO api_idempotency(
                    tenant_id,idempotency_key,request_hash,response_json,status
                ) VALUES(
                    CAST(:tenant AS uuid),:key,:hash,'{"seeded":true}'::jsonb,'COMPLETED'
                )
            """), {
                "tenant": seeded["tenant_id"], "key": idempotency_key,
                "hash": "0" * 64,
            })
            await db.execute(text("""
                INSERT INTO sms_messages(
                    id,tenant_id,thread_id,direction,number_id,remote_e164,
                    body,encoding,parts_count,agg_status
                ) VALUES(
                    CAST(:id AS uuid),CAST(:tenant AS uuid),CAST(:thread AS uuid),
                    'MT',CAST(:number AS uuid),'+48500999888',
                    'Potwierdzamy odbiór wiadomości.','GSM7',1,'QUEUED'
                )
            """), {
                "id": mt_message_id, "tenant": seeded["tenant_id"],
                "thread": str(mo["thread_id"]),
                "number": seeded["number_id"],
            })
            await db.execute(text("""
                INSERT INTO sms_outbound_outbox(
                    message_id,tenant_id,idempotency_key,status
                ) VALUES(
                    CAST(:message AS uuid),CAST(:tenant AS uuid),:key,'PENDING'
                )
            """), {
                "message": mt_message_id, "tenant": seeded["tenant_id"],
                "key": idempotency_key,
            })

    # Use the real durable RabbitMQ publisher and consumer. Only the handset
    # network boundary is replaced with a deterministic provider response.
    monkeypatch.setattr(
        sms_queue.settings,
        "rabbitmq_url",
        "amqp://sms_gateway_e2e:sms_gateway_e2e_test_only@127.0.0.1:5673/",
    )
    stop = asyncio.Event()
    consumer_task = asyncio.create_task(sms_queue.run_sms_outbound_worker(stop))
    publisher_task = asyncio.create_task(sms_queue.publish_pending_sms_jobs(stop))
    try:
        state = await _wait_for_submitted_sms(pg, mt_message_id, timeout_seconds=25)
    finally:
        stop.set()
        for task in (publisher_task, consumer_task):
            task.cancel()
        await asyncio.gather(publisher_task, consumer_task, return_exceptions=True)
        await sms_queue.queue_broker.close()
    assert state["agg_status"] == "ENROUTE"
    assert state["attempts"] == 1
    async with pg() as db:
        mt_thread_id = (await db.execute(text("SELECT thread_id FROM sms_messages WHERE id=CAST(:id AS uuid)"), {"id": mt_message_id})).scalar_one()
    assert str(mt_thread_id) == str(mo["thread_id"])
    assert state["status"] == "SUBMITTED"
    assert state["provider_message_id"] == "provider-" + mt_message_id

    # Provider sent event creates segment correlation; delivered event finalizes it.
    await _deliver_signed_android_event(
        receiver,
        seeded,
        main._process_android_gateway_event,
        "sms:sent",
        {"messageId": mt_message_id, "partsCount": 1},
    )
    await _deliver_signed_android_event(
        receiver,
        seeded,
        main._process_android_gateway_event,
        "sms:delivered",
        {"messageId": mt_message_id},
    )

    async with pg() as db:
        final = (await db.execute(text("""
            SELECT m.agg_status,p.dlr_state,p.done_at,o.status,
                   (SELECT COUNT(*) FROM gateway_webhook_events
                    WHERE gateway_device_id=CAST(:device AS uuid)
                      AND processing_status='PROCESSED') AS processed_webhooks
            FROM sms_messages m
            JOIN sms_parts_dlr p ON p.message_id=m.id
            JOIN sms_outbound_outbox o ON o.message_id=m.id
            WHERE m.id=CAST(:id AS uuid)
        """), {
            "id": mt_message_id,
            "device": seeded["device_id"],
        })).mappings().one()
    assert final["agg_status"] == "DELIVRD"
    assert final["dlr_state"] == "DELIVRD"
    assert final["done_at"] is not None
    assert final["status"] == "SUBMITTED"
    assert final["processed_webhooks"] == 3


async def _deliver_signed_android_event(
    receiver,
    seeded,
    process_event,
    event_type: str,
    payload: dict,
):
    envelope = {
        "id": f"postgres-e2e-{uuid.uuid4()}",
        "webhookId": android_webhook_id(seeded["device_id"], event_type),
        "deviceId": "provider-e2e",
        "event": event_type,
        "payload": payload,
    }
    raw_body = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    timestamp = str(int(time.time()))
    signature = hmac.new(
        TEST_WEBHOOK_SIGNING_KEY.encode("utf-8"),
        raw_body + timestamp.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return await receiver.handle(
        device_id=seeded["device_id"],
        raw_body=raw_body,
        signature=signature,
        timestamp=timestamp,
        process_event=process_event,
    )


async def _wait_for_submitted_sms(sessions, message_id: str, *, timeout_seconds: float):
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    last_state = None
    while asyncio.get_running_loop().time() < deadline:
        async with sessions() as db:
            last_state = (await db.execute(text("""
                SELECT m.agg_status,o.status,o.attempts,m.provider_message_id
                FROM sms_messages m
                JOIN sms_outbound_outbox o ON o.message_id=m.id
                WHERE m.id=CAST(:id AS uuid)
            """), {"id": message_id})).mappings().one()
        if last_state["status"] == "SUBMITTED":
            return last_state
        if last_state["status"] in {"FAILED", "UNKNOWN"}:
            raise AssertionError(f"RabbitMQ worker ended in {last_state['status']}")
        await asyncio.sleep(0.1)
    raise TimeoutError(f"RabbitMQ SMS job was not submitted; last state={last_state!r}")


async def _noop(*args, **kwargs):
    return None


@pytest.mark.asyncio
async def test_postgres_duplicate_rabbitmq_delivery_submits_android_sms_once(pg, monkeypatch):
    """Two real RabbitMQ deliveries for one message must cause one provider call."""
    from app import sms_queue

    seeded = await _seed_android_gateway(pg, monkeypatch)
    message_id = str(uuid.uuid4())
    idempotency_key = "duplicate-rabbitmq-" + str(uuid.uuid4())
    thread_id = str(uuid.uuid4())

    async with pg() as db:
        async with db.begin():
            await db.execute(text("""
                INSERT INTO api_idempotency(
                    tenant_id,idempotency_key,request_hash,response_json,status
                ) VALUES(
                    CAST(:tenant AS uuid),:key,:hash,'{"seeded":true}'::jsonb,'COMPLETED'
                )
            """), {
                "tenant": seeded["tenant_id"],
                "key": idempotency_key,
                "hash": hashlib.sha256(idempotency_key.encode()).hexdigest(),
            })
            await db.execute(text("""
                INSERT INTO sms_messages(
                    id,tenant_id,thread_id,direction,number_id,remote_e164,
                    body,encoding,parts_count,agg_status
                ) VALUES(
                    CAST(:id AS uuid),CAST(:tenant AS uuid),CAST(:thread AS uuid),
                    'MT',CAST(:number AS uuid),'+48500999888',
                    'Test odporności na duplikaty','GSM7',1,'QUEUED'
                )
            """), {
                "id": message_id,
                "tenant": seeded["tenant_id"],
                "thread": thread_id,
                "number": seeded["number_id"],
            })
            await db.execute(text("""
                INSERT INTO sms_outbound_outbox(
                    message_id,tenant_id,idempotency_key,status
                ) VALUES(
                    CAST(:message AS uuid),CAST(:tenant AS uuid),:key,'PUBLISHED'
                )
            """), {
                "message": message_id,
                "tenant": seeded["tenant_id"],
                "key": idempotency_key,
            })

    monkeypatch.setattr(
        sms_queue.settings,
        "rabbitmq_url",
        "amqp://sms_gateway_e2e:sms_gateway_e2e_test_only@127.0.0.1:5673/",
    )
    monkeypatch.setattr(sms_queue.ws_manager, "publish", _noop)

    provider_calls = []

    async def fake_android_submit(job, *, message_id):
        provider_calls.append(message_id)
        await asyncio.sleep(0.1)
        return SimpleNamespace(provider_message_id="provider-" + message_id)

    monkeypatch.setattr(
        sms_queue.sms_transport_router,
        "submit_android_sms",
        fake_android_submit,
    )

    deliveries = 0
    both_deliveries_processed = asyncio.Event()
    original_process_sms_job = sms_queue.process_sms_job

    async def observe_delivery(delivered_message_id):
        nonlocal deliveries
        await original_process_sms_job(delivered_message_id)
        deliveries += 1
        if deliveries == 2:
            both_deliveries_processed.set()

    monkeypatch.setattr(sms_queue, "process_sms_job", observe_delivery)

    stop = asyncio.Event()
    worker_task = None
    try:
        # Purge only the isolated integration queues so repeated test runs are
        # independent of messages left by an interrupted prior run.
        await sms_queue.queue_broker.connect()
        main_queue = await sms_queue.queue_broker.consumer_channel.get_queue(
            sms_queue.SMS_QUEUE_NAME
        )
        dead_letter_queue = await sms_queue.queue_broker.consumer_channel.get_queue(
            sms_queue.SMS_DLQ_NAME
        )
        await main_queue.purge()
        await dead_letter_queue.purge()

        # Publish the same persistent message reference twice through the real
        # publisher. The worker must serialize the DB claim and submit once.
        await sms_queue.queue_broker.publish_sms_job(message_id)
        await sms_queue.queue_broker.publish_sms_job(message_id)
        worker_task = asyncio.create_task(sms_queue.run_sms_outbound_worker(stop))
        await asyncio.wait_for(both_deliveries_processed.wait(), timeout=20)
        stop.set()
        worker_task.cancel()
        await asyncio.gather(worker_task, return_exceptions=True)
    finally:
        stop.set()
        if worker_task is not None and not worker_task.done():
            worker_task.cancel()
            await asyncio.gather(worker_task, return_exceptions=True)
        await sms_queue.queue_broker.close()

    async with pg() as db:
        final = (await db.execute(text("""
            SELECT o.status,o.attempts,m.agg_status,m.provider_message_id
            FROM sms_outbound_outbox o
            JOIN sms_messages m ON m.id=o.message_id
            WHERE o.message_id=CAST(:message AS uuid)
        """), {"message": message_id})).mappings().one()

    assert deliveries == 2
    assert provider_calls == [message_id]
    assert final["status"] == "SUBMITTED"
    assert final["attempts"] == 1
    assert final["agg_status"] == "ENROUTE"
    assert final["provider_message_id"] == "provider-" + message_id



@pytest.mark.asyncio
async def test_postgres_rabbitmq_dead_letter_and_preclaim_retry(pg, monkeypatch):
    """Malformed envelopes reach DLQ and pre-claim failures are safely redelivered."""
    from app import sms_queue

    seeded = await _seed_android_gateway(pg, monkeypatch)
    message_id = str(uuid.uuid4())
    idempotency_key = "rabbitmq-retry-" + str(uuid.uuid4())

    async with pg() as db:
        async with db.begin():
            await db.execute(text("""
                INSERT INTO api_idempotency(
                    tenant_id,idempotency_key,request_hash,response_json,status
                ) VALUES(
                    CAST(:tenant AS uuid),:key,:hash,'{"seeded":true}'::jsonb,'COMPLETED'
                )
            """), {
                "tenant": seeded["tenant_id"],
                "key": idempotency_key,
                "hash": hashlib.sha256(idempotency_key.encode()).hexdigest(),
            })
            await db.execute(text("""
                INSERT INTO sms_messages(
                    id,tenant_id,thread_id,direction,number_id,remote_e164,
                    body,encoding,parts_count,agg_status
                ) VALUES(
                    CAST(:id AS uuid),CAST(:tenant AS uuid),CAST(:thread AS uuid),
                    'MT',CAST(:number AS uuid),'+48500999888',
                    'Test ponowienia po błędzie claimu','GSM7',1,'QUEUED'
                )
            """), {
                "id": message_id,
                "tenant": seeded["tenant_id"],
                "thread": str(uuid.uuid4()),
                "number": seeded["number_id"],
            })
            await db.execute(text("""
                INSERT INTO sms_outbound_outbox(
                    message_id,tenant_id,idempotency_key,status
                ) VALUES(
                    CAST(:message AS uuid),CAST(:tenant AS uuid),:key,'PUBLISHED'
                )
            """), {
                "message": message_id,
                "tenant": seeded["tenant_id"],
                "key": idempotency_key,
            })

    monkeypatch.setattr(
        sms_queue.settings,
        "rabbitmq_url",
        "amqp://sms_gateway_e2e:sms_gateway_e2e_test_only@127.0.0.1:5673/",
    )
    monkeypatch.setattr(sms_queue.ws_manager, "publish", _noop)

    provider_calls = []

    async def fake_android_submit(job, *, message_id):
        provider_calls.append(message_id)
        return SimpleNamespace(provider_message_id="provider-" + message_id)

    monkeypatch.setattr(
        sms_queue.sms_transport_router,
        "submit_android_sms",
        fake_android_submit,
    )

    claim_attempts = 0
    original_claim = sms_queue._claim_sms_job

    async def fail_before_first_claim_commit(candidate_id):
        nonlocal claim_attempts
        claim_attempts += 1
        if claim_attempts == 1:
            raise RuntimeError("simulated transient PostgreSQL failure before claim")
        return await original_claim(candidate_id)

    monkeypatch.setattr(
        sms_queue,
        "_claim_sms_job",
        fail_before_first_claim_commit,
    )

    stop = asyncio.Event()
    worker_task = None
    dead_letter_task = None
    dead_letter_body = None
    try:
        await sms_queue.queue_broker.connect()
        main_queue = await sms_queue.queue_broker.consumer_channel.get_queue(
            sms_queue.SMS_QUEUE_NAME
        )
        dead_letter_queue = await sms_queue.queue_broker.consumer_channel.get_queue(
            sms_queue.SMS_DLQ_NAME
        )
        await main_queue.purge()
        await dead_letter_queue.purge()

        async def receive_one_dead_letter():
            async with dead_letter_queue.iterator() as iterator:
                message = await asyncio.wait_for(iterator.__anext__(), timeout=15)
                body = message.body
                await message.ack()
                return body

        dead_letter_task = asyncio.create_task(receive_one_dead_letter())
        malformed_body = b'{"message_id":"not-a-uuid"}'
        await sms_queue.queue_broker.publisher_channel.default_exchange.publish(
            sms_queue.aio_pika.Message(
                body=malformed_body,
                content_type="application/json",
                delivery_mode=sms_queue.aio_pika.DeliveryMode.PERSISTENT,
            ),
            routing_key=sms_queue.SMS_QUEUE_NAME,
            mandatory=True,
        )

        worker_task = asyncio.create_task(sms_queue.run_sms_outbound_worker(stop))
        dead_letter_body = await asyncio.wait_for(dead_letter_task, timeout=20)
        await sms_queue.queue_broker.publish_sms_job(message_id)
        state = await _wait_for_submitted_sms(
            pg,
            message_id,
            timeout_seconds=20,
        )
    finally:
        stop.set()
        for task in (worker_task, dead_letter_task):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        await sms_queue.queue_broker.close()

    assert dead_letter_body == b'{"message_id":"not-a-uuid"}'
    assert claim_attempts == 2
    assert provider_calls == [message_id]
    assert state["status"] == "SUBMITTED"
    assert state["attempts"] == 1
    assert state["agg_status"] == "ENROUTE"
    assert state["provider_message_id"] == "provider-" + message_id
