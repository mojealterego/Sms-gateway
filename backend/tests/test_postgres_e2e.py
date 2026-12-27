"""Real-PostgreSQL integration tests for Android webhook concurrency and SMS lifecycle.

Run only against a disposable database initialized from db/init.sql:
TEST_DATABASE_URL=postgresql+asyncpg://.../sms_gateway_test pytest -m postgres_e2e -q
"""
from __future__ import annotations

import asyncio
import os
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.android_webhook_receiver import AndroidWebhookError, AndroidWebhookReceiver


pytestmark = pytest.mark.postgres_e2e


@pytest_asyncio.fixture
async def pg(monkeypatch):
    database_url = os.getenv("TEST_DATABASE_URL", "").strip()
    if not database_url:
        pytest.skip("Set TEST_DATABASE_URL to an isolated PostgreSQL test database")
    if not database_url.startswith("postgresql+asyncpg://"):
        pytest.fail("TEST_DATABASE_URL must use postgresql+asyncpg")
    database_name = database_url.rsplit("/", 1)[-1].split("?", 1)[0]
    if "test" not in database_name.lower():
        pytest.fail("Refusing to run destructive integration cleanup outside a database containing 'test'")

    engine = create_async_engine(database_url, pool_size=8, max_overflow=8)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.android_webhook_receiver.SessionLocal", sessions)
    monkeypatch.setattr("app.main.SessionLocal", sessions)
    monkeypatch.setattr("app.sms_queue.SessionLocal", sessions)

    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
    yield sessions
    await engine.dispose()


async def _seed_android_gateway(sessions):
    tenant_id = str(uuid.uuid4())
    device_id = str(uuid.uuid4())
    sim_id = str(uuid.uuid4())
    number_id = str(uuid.uuid4())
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
                "password": b"test-ciphertext", "signing": b"test-ciphertext",
            })
            await db.execute(text("""
                INSERT INTO gateway_sims(
                    id,tenant_id,gateway_device_id,sim_number,slot_index,
                    phone_number,carrier_name,status,sms_cost_micropln
                ) VALUES(
                    CAST(:id AS uuid),CAST(:tenant AS uuid),CAST(:device AS uuid),
                    1,0,'+48500100200','E2E carrier','ACTIVE',150000
                )
            """), {"id": sim_id, "tenant": tenant_id, "device": device_id})
            await db.execute(text("""
                INSERT INTO number_pool(
                    id,tenant_id,e164_number,carrier_id,capabilities,status,
                    verified_at,sms_transport,gateway_sim_id
                ) VALUES(
                    CAST(:id AS uuid),CAST(:tenant AS uuid),'+48500100200',
                    'android-sim',
                    '{"sms_mo":true,"sms_mt":true,"voice_out":false,"voice_in":false}'::jsonb,
                    'ACTIVE',now(),'ANDROID',CAST(:sim AS uuid)
                )
            """), {"id": number_id, "tenant": tenant_id, "sim": sim_id})
    return {
        "tenant_id": tenant_id,
        "device_id": device_id,
        "sim_id": sim_id,
        "number_id": number_id,
    }


async def _cleanup_tenant(sessions, tenant_id):
    async with sessions() as db:
        async with db.begin():
            await db.execute(text("""
                DELETE FROM gateway_cost_ledger WHERE tenant_id=CAST(:tenant AS uuid)
            """), {"tenant": tenant_id})
            await db.execute(text("""
                DELETE FROM webhook_outbox WHERE tenant_id=CAST(:tenant AS uuid)
            """), {"tenant": tenant_id})
            await db.execute(text("""
                DELETE FROM sms_outbound_outbox WHERE tenant_id=CAST(:tenant AS uuid)
            """), {"tenant": tenant_id})
            await db.execute(text("""
                DELETE FROM sms_parts_dlr WHERE message_id IN (
                    SELECT id FROM sms_messages WHERE tenant_id=CAST(:tenant AS uuid)
                )
            """), {"tenant": tenant_id})
            await db.execute(text("""
                DELETE FROM sms_messages WHERE tenant_id=CAST(:tenant AS uuid)
            """), {"tenant": tenant_id})
            await db.execute(text("""
                DELETE FROM api_idempotency WHERE tenant_id=CAST(:tenant AS uuid)
            """), {"tenant": tenant_id})
            await db.execute(text("""
                DELETE FROM number_pool WHERE tenant_id=CAST(:tenant AS uuid)
            """), {"tenant": tenant_id})
            await db.execute(text("""
                DELETE FROM gateway_webhook_events WHERE tenant_id=CAST(:tenant AS uuid)
            """), {"tenant": tenant_id})
            await db.execute(text("""
                DELETE FROM gateway_sims WHERE tenant_id=CAST(:tenant AS uuid)
            """), {"tenant": tenant_id})
            await db.execute(text("""
                DELETE FROM gateway_devices WHERE tenant_id=CAST(:tenant AS uuid)
            """), {"tenant": tenant_id})
            await db.execute(text("""
                DELETE FROM sticky_sender_routes WHERE tenant_id=CAST(:tenant AS uuid)
            """), {"tenant": tenant_id})
            await db.execute(text("DELETE FROM tenants WHERE id=CAST(:tenant AS uuid)"), {"tenant": tenant_id})


@pytest.mark.asyncio
async def test_postgres_concurrent_webhook_claim_and_attempt_fencing(pg):
    seeded = await _seed_android_gateway(pg)
    receiver = AndroidWebhookReceiver()
    event_id = "concurrent-" + str(uuid.uuid4())
    try:
        results = await asyncio.gather(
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
    finally:
        await _cleanup_tenant(pg, seeded["tenant_id"])


@pytest.mark.asyncio
async def test_postgres_android_mo_to_mt_submission_and_final_dlr(pg, monkeypatch):
    from app import main, sms_queue

    seeded = await _seed_android_gateway(pg)
    monkeypatch.setattr(main, "publish_ws_best_effort", _noop)
    monkeypatch.setattr(sms_queue.ws_manager, "publish", _noop)

    async def fake_android_submit(job, *, message_id):
        return SimpleNamespace(provider_message_id="provider-" + message_id)

    monkeypatch.setattr(
        sms_queue.sms_transport_router, "submit_android_sms", fake_android_submit
    )

    mt_message_id = str(uuid.uuid4())
    idempotency_key = "postgres-e2e-" + str(uuid.uuid4())
    try:
        # Inbound MO is handled by the same domain event processor used by the webhook route.
        await main._process_android_gateway_event(
            seeded["tenant_id"],
            seeded["device_id"],
            {
                "id": "mo-" + str(uuid.uuid4()),
                "event": "sms:received",
                "deviceId": "provider-e2e",
                "payload": {
                    "sender": "+48500999888",
                    "recipient": "+48500100200",
                    "message": {"text": "Czy otrzymam potwierdzenie?"},
                    "simNumber": 1,
                },
            },
        )

        async with pg() as db:
            mo = (await db.execute(text("""
                SELECT id,direction,body,agg_status,gateway_event_id
                FROM sms_messages
                WHERE tenant_id=CAST(:tenant AS uuid) AND direction='MO'
                  AND gateway_event_id LIKE 'mo-%'
            """), {"tenant": seeded["tenant_id"]})).mappings().one()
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
                    "thread": mo["thread_id"] if "thread_id" in mo else str(uuid.uuid4()),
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

        await sms_queue.process_sms_job(mt_message_id)

        async with pg() as db:
            state = (await db.execute(text("""
                SELECT m.agg_status,o.status,m.provider_message_id
                FROM sms_messages m JOIN sms_outbound_outbox o ON o.message_id=m.id
                WHERE m.id=CAST(:id AS uuid)
            """), {"id": mt_message_id})).mappings().one()
        assert state["agg_status"] == "ENROUTE"
        assert state["status"] == "SUBMITTED"
        assert state["provider_message_id"] == "provider-" + mt_message_id

        # Provider sent event creates segment correlation; delivered event finalizes it.
        await main._process_android_gateway_event(
            seeded["tenant_id"], seeded["device_id"],
            {
                "id": "sent-" + str(uuid.uuid4()), "event": "sms:sent",
                "deviceId": "provider-e2e",
                "payload": {"messageId": mt_message_id, "partsCount": 1},
            },
        )
        await main._process_android_gateway_event(
            seeded["tenant_id"], seeded["device_id"],
            {
                "id": "dlr-" + str(uuid.uuid4()), "event": "sms:delivered",
                "deviceId": "provider-e2e",
                "payload": {"messageId": mt_message_id},
            },
        )

        async with pg() as db:
            final = (await db.execute(text("""
                SELECT m.agg_status,p.dlr_state,p.done_at,o.status
                FROM sms_messages m
                JOIN sms_parts_dlr p ON p.message_id=m.id
                JOIN sms_outbound_outbox o ON o.message_id=m.id
                WHERE m.id=CAST(:id AS uuid)
            """), {"id": mt_message_id})).mappings().one()
        assert final["agg_status"] == "DELIVRD"
        assert final["dlr_state"] == "DELIVRD"
        assert final["done_at"] is not None
        assert final["status"] == "SUBMITTED"
    finally:
        await _cleanup_tenant(pg, seeded["tenant_id"])


async def _noop(*args, **kwargs):
    return None
