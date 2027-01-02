import asyncio
import base64
import hashlib
import hmac
import json
import logging
from pathlib import Path
from urllib.parse import urlencode
from fastapi.responses import PlainTextResponse
import uuid
from contextlib import asynccontextmanager
from datetime import datetime,timezone,timedelta
from fastapi import Depends,FastAPI,File,Header,HTTPException,Request,UploadFile,WebSocket,WebSocketDisconnect,Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials,HTTPBearer
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .config import reveal_secret,settings
from .communication_catalog import PROFILES, IntegrationMode, get_profile, list_profiles, validate_profile_request
from .communication_emulators import local_communication_emulator
from .security_intelligence import classify_signals, list_threat_classes
from .omega_x_engine import OmegaXInputError, correlate_observations, list_capabilities, sanitize_observation
from .android_gateway import ANDROID_WEBHOOK_EVENTS
from .android_webhook_payload import normalize_android_failure_reason
from .android_webhook_receiver import AndroidWebhookError,android_webhook_receiver
from .gateway_device_registry import gateway_device_registry
from .gateway_cost_ledger import gateway_cost_ledger
from .gateway_health_monitor import run_gateway_health_monitor
from .sim_number_pool import sim_number_pool
from .db import SessionLocal,close_resources,get_db,get_redis,init_resources
from .dlr_state import aggregate_dlr_states, resolve_dlr_transition
from .freeswitch_esl import FreeSwitchESL,FreeSwitchError
from .jasmin_client import JasminClient,JasminError
from .jasmin_dlr import JasminDlrError,parse_native_dlr
from .jasmin_mo import JasminMoError,parse_native_mo
from .logging_security import QuerySecretRedactionFilter
from .privileged_runtime import privileged_runtime
from .virtual_phone import (
    CallState,
    create_proxy_session,
    generate_candidate_batch,
    generate_reverse_alias,
    issue_outbound_identity,
    normalize_e164,
    ProxySession,
    resolve_proxy_callback,
    transition_call,
    VirtualPhoneError,
)
from .sip_routing import SipRouteRecord, SipRoutingRequest, SipRoutingUseCase, SipRouteError
from .virtual_phone_advanced import VanityNumberEngine, VanityTier, resolve_enum_route
from .cisza_bridge import CiszaBridge, CiszaBridgeError, create_envelope
from .ai_control_plane import (
    AIControlPlaneError,
    choose_model,
    download_hf_gguf,
    safe_model_path,
    validate_hf_model,
    validate_provider_url,
)
from .ai_crypto import AICredentialError, encrypt_provider_key, provider_key_fingerprint, decrypt_provider_key
from .pqc_policy import list_crypto_capabilities
from .number_pool import rotate_pool_number,select_sender,verify_clip_ownership
from .mo_ingestion import InboundSmsValidationError,prepare_inbound_sms
from .schemas import (AIAgentPlanRequest, AIChatRequest, AIProviderCreate, AIProviderOut, AIRouteRequest, GGUFModelCreate, GGUFModelOut, ConsentCreate,ConsentWithdrawalRequest,GatewayCostCreateRequest,GatewayDeviceCreateRequest,GatewayDeviceOut,GatewayDeviceStatusRequest,GatewaySimOut,GatewaySimPricingRequest,GatewaySimStatusRequest,GatewayTenantPricingRequest,JasminDlr,JasminMo,MockMoSimulateRequest,NumberCreateRequest,NumberPoolOut,NumberStatusUpdate,InboundRouteRequest,PoolStrategy,RotateNumberRequest,SendSmsRequest,VoiceCallRequest,WebRtcTokenRequest,WebRtcTokenResponse)
from .security import (SecurityError,check_geo_fencing,enforce_sms_rate_limits,generate_ephemeral_sip_password,generate_sip_digest_ha1,generate_turn_credentials,validate_webhook_url,verify_api_key,verify_callback_signature)
from .sms_utils import calculate_segments,normalize_e164_pl,normalize_smsc_id,validate_polish_sms_content
from .workers import expiry_loop, run_dlr_health_and_expiry_sweeper, run_webhook_outbox_worker
from .sms_queue import queue_broker, publish_pending_sms_jobs, run_sms_outbound_worker
from .ws_manager import ws_manager

logging.basicConfig(level=getattr(logging,settings.log_level.upper(),logging.INFO))
logging.getLogger("uvicorn.access").addFilter(QuerySecretRedactionFilter())
logger=logging.getLogger("gateway")
bearer=HTTPBearer(auto_error=False)
jasmin=JasminClient()
freeswitch=FreeSwitchESL()
worker_stop=asyncio.Event()
worker_tasks:list[asyncio.Task]=[]

async def require_api_key(credentials:HTTPAuthorizationCredentials|None=Depends(bearer))->str:
    token=credentials.credentials if credentials else None
    if not verify_api_key(token):
        raise HTTPException(401,"Invalid API credentials",headers={"WWW-Authenticate":"Bearer"})
    return settings.default_tenant_id

async def publish_ws_best_effort(tenant_id: str, event: dict) -> None:
    """WebSocket notifications are ephemeral; durable state is committed separately."""
    try:
        await ws_manager.publish(tenant_id, event)
    except Exception as exc:
        logger.warning(
            "websocket_publish_failed event_type=%s error_type=%s",
            str(event.get("type", "unknown")),
            type(exc).__name__,
        )

async def enqueue_sms_webhook(
    db: AsyncSession,
    message_id: str,
    event_type: str,
    data: dict,
) -> None:
    """Append a customer webhook event in the same DB transaction as its state change."""
    row = (await db.execute(
        text("""
            SELECT tenant_id, webhook_url
            FROM sms_outbound_outbox
            WHERE message_id = CAST(:message_id AS uuid)
        """),
        {"message_id": message_id},
    )).mappings().first()
    if not row or not row["webhook_url"]:
        return
    await db.execute(
        text("""
            INSERT INTO webhook_outbox(tenant_id, event_type, destination_url, payload)
            VALUES(:tenant, :event_type, :url, CAST(:payload AS jsonb))
        """),
        {
            "tenant": str(row["tenant_id"]),
            "event_type": event_type,
            "url": row["webhook_url"],
            "payload": json.dumps(data, ensure_ascii=False),
        },
    )

async def refresh_sms_aggregate(db: AsyncSession, message_id: str) -> dict:
    """Serialize message aggregation and compute it with the shared pure state machine."""
    await db.execute(
        text("""
            SELECT id
            FROM sms_messages
            WHERE id = CAST(:message_id AS uuid)
            FOR UPDATE
        """),
        {"message_id": message_id},
    )
    part_states = (await db.execute(
        text("""
            SELECT dlr_state
            FROM sms_parts_dlr
            WHERE message_id = CAST(:message_id AS uuid)
            ORDER BY part_seq
        """),
        {"message_id": message_id},
    )).scalars().all()
    try:
        aggregate = aggregate_dlr_states(part_states)
    except ValueError as exc:
        raise HTTPException(409, "SMS has no DLR parts to aggregate") from exc

    row = (await db.execute(
        text("""
            UPDATE sms_messages
            SET agg_status = :agg_status,
                finalized_at = CASE
                    WHEN :agg_status IN ('DELIVRD', 'PARTIAL', 'UNDELIV', 'EXPIRED', 'FAILED')
                    THEN CASE
                        WHEN agg_status IS DISTINCT FROM :agg_status THEN now()
                        ELSE COALESCE(finalized_at, now())
                    END
                    ELSE finalized_at
                END
            WHERE id = CAST(:message_id AS uuid)
            RETURNING tenant_id, agg_status
        """),
        {"message_id": message_id, "agg_status": aggregate},
    )).mappings().one()
    return {
        "tenant_id": str(row["tenant_id"]),
        "agg_status": row["agg_status"],
    }

@asynccontextmanager
async def lifespan(_:FastAPI):
    global worker_tasks
    await init_resources()
    try:
        await queue_broker.connect()
    except Exception:
        try:
            await queue_broker.close()
        finally:
            await close_resources()
        raise

    worker_stop.clear()
    worker_tasks = [
        asyncio.create_task(expiry_loop(worker_stop), name="sms-expiry-worker"),
        asyncio.create_task(publish_pending_sms_jobs(worker_stop), name="sms-outbox-publisher"),
        asyncio.create_task(run_sms_outbound_worker(worker_stop), name="sms-outbound-consumer"),
        asyncio.create_task(
            run_dlr_health_and_expiry_sweeper(worker_stop),
            name="sms-dlr-health-sweeper",
        ),
        asyncio.create_task(
            run_webhook_outbox_worker(worker_stop),
            name="customer-webhook-outbox",
        ),
        asyncio.create_task(
            run_gateway_health_monitor(worker_stop),
            name="android-gateway-health-monitor",
        ),
    ]
    try:
        yield
    finally:
        worker_stop.set()
        for task in worker_tasks:
            task.cancel()
        if worker_tasks:
            await asyncio.gather(*worker_tasks, return_exceptions=True)
        worker_tasks = []
        try:
            await queue_broker.close()
        finally:
            await close_resources()

app=FastAPI(title="PL Telco Gateway",version="0.1.0",lifespan=lifespan)
app.add_middleware(CORSMiddleware,allow_origins=["http://localhost:8080","http://localhost:5173"],
    allow_credentials=False,allow_methods=["GET","POST","PUT","PATCH","DELETE","OPTIONS"],
    allow_headers=["Authorization","Content-Type","Idempotency-Key","X-Jasmin-Signature"])


@app.post("/internal/android/webhooks/{device_id}")
async def android_gateway_webhook(
    device_id: str,
    request: Request,
    x_signature: str = Header(default="", alias="X-Signature"),
    x_timestamp: str = Header(default="", alias="X-Timestamp"),
):
    raw_body = await request.body()
    try:
        result = await android_webhook_receiver.handle(
            device_id=device_id,
            raw_body=raw_body,
            signature=x_signature,
            timestamp=x_timestamp,
            process_event=_process_android_gateway_event,
        )
    except AndroidWebhookError as exc:
        raise HTTPException(exc.http_status, exc.error_code) from exc
    return result


@app.get("/health/live")
async def health_live():
    return {"status":"ok"}

@app.get("/health")
async def health():
    return {
        "status": "ok",
        "sms_mode": settings.jasmin_mode,
        "voice_mode": settings.freeswitch_mode,
        "communication_profiles": len(PROFILES),
        "communication_simulator_profiles": len(local_communication_emulator.profiles()),
        "omega_privileged_runtime": privileged_runtime.describe(),
    }

@app.get("/v1/communication/profiles")
async def communication_profiles(
    mode: str | None = Query(default=None),
    family: str | None = Query(default=None),
    tenant: str = Depends(require_api_key),
):
    del tenant
    selected_mode = None
    if mode:
        try:
            selected_mode = IntegrationMode(mode)
        except ValueError as exc:
            raise HTTPException(422, "mode must be active, simulator or catalog-only") from exc
    return {"profiles": list_profiles(mode=selected_mode, family=family)}


@app.get("/v1/communication/profiles/{profile_key}")
async def communication_profile(profile_key: str, tenant: str = Depends(require_api_key)):
    del tenant
    try:
        return get_profile(profile_key)
    except KeyError as exc:
        raise HTTPException(404, "Unknown communication profile") from exc


@app.post("/v1/communication/validate")
async def validate_communication_profile(payload: dict, tenant: str = Depends(require_api_key)):
    del tenant
    key = str(payload.get("profile", ""))
    payload_kind = str(payload.get("payload_kind", ""))
    try:
        return validate_profile_request(key, payload_kind=payload_kind)
    except KeyError as exc:
        raise HTTPException(404, "Unknown communication profile") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/v1/security/threat-classes")
async def communication_threat_classes(tenant: str = Depends(require_api_key)):
    del tenant
    return {"threat_classes": list_threat_classes(), "defensive_only": True}


@app.post("/v1/security/classify-signals")
async def classify_communication_signals(payload: dict, tenant: str = Depends(require_api_key)):
    del tenant
    signals = payload.get("signals", [])
    if not isinstance(signals, list) or len(signals) > 100:
        raise HTTPException(422, "signals must be a list with at most 100 entries")
    return {"matches": classify_signals(signals), "defensive_only": True}


@app.get("/v1/omega-x/capabilities")
async def omega_x_capabilities(tenant: str = Depends(require_api_key)):
    del tenant
    return {"engine": "OMEGA-X", "capabilities": list_capabilities(), "defensive_only": True}


@app.post("/v1/omega-x/observations")
async def omega_x_observation(payload: dict, tenant: str = Depends(require_api_key)):
    del tenant
    try:
        observation = sanitize_observation(payload)
    except OmegaXInputError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"accepted": True, "observation": observation, "mode": "metadata-only", "defensive_only": True}


@app.post("/v1/omega-x/correlate")
async def omega_x_correlate(payload: dict, tenant: str = Depends(require_api_key)):
    del tenant
    observations = payload.get("observations", [])
    try:
        return correlate_observations(observations)
    except OmegaXInputError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/v1/communication/emulate")
async def emulate_communication(payload: dict, tenant: str = Depends(require_api_key)):
    del tenant
    try:
        return local_communication_emulator.emit(
            profile=str(payload.get("profile", "")),
            payload_kind=str(payload.get("payload_kind", "metadata")),
            payload=payload.get("payload", {}),
            sender=str(payload.get("sender", "virtual-sender")),
            recipient=str(payload.get("recipient", "virtual-recipient")),
        )
    except KeyError as exc:
        raise HTTPException(404, "Unknown communication profile") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/v1/virtual-phone/numbers/generate")
async def generate_virtual_numbers(payload: dict, tenant: str = Depends(require_api_key), db: AsyncSession = Depends(get_db)):
    prefix = str(payload.get("prefix", "+48"))
    count = int(payload.get("count", 8))
    try:
        candidates = generate_candidate_batch(prefix, count)
        async with db.begin():
            for candidate in candidates:
                await db.execute(text("""
                    INSERT INTO virtual_numbers(
                        tenant_id, e164_number, alias_pattern, status, tier, vanity_score
                    ) VALUES(CAST(:tenant AS uuid), :e164, :alias, :status, :tier, :score)
                    ON CONFLICT (tenant_id, alias_pattern) DO NOTHING
                """), {
                    "tenant": tenant,
                    "e164": candidate.e164,
                    "alias": candidate.alias,
                    "status": candidate.status,
                    "tier": candidate.tier.value,
                    "score": candidate.score,
                })
        return {"numbers": [candidate.__dict__ for candidate in candidates], "operator_verified": False}
    except (ValueError, VirtualPhoneError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/v1/virtual-phone/vanity/generate")
async def generate_advanced_vanity_numbers(payload: dict, tenant: str = Depends(require_api_key)):
    del tenant
    try:
        target = VanityTier(str(payload.get("tier", VanityTier.STANDARD.value)).upper())
        count = int(payload.get("count", 10))
        candidates = VanityNumberEngine().generate(str(payload.get("prefix", "+48")), target=target, count=count)
        return {"numbers": [candidate.__dict__ for candidate in candidates], "ownership_status": "CANDIDATE_UNVERIFIED"}
    except (ValueError, VirtualPhoneError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/v1/virtual-phone/cli/validate")
async def validate_virtual_cli(payload: dict, tenant: str = Depends(require_api_key), db: AsyncSession = Depends(get_db)):
    try:
        cli = normalize_e164(str(payload.get("cli", "")))
        row = (await db.execute(text("""
            SELECT e164_number, tenant_id, verified_at
            FROM number_pool
            WHERE tenant_id=CAST(:tenant AS uuid)
              AND e164_number=:cli
              AND status='ACTIVE'
              AND verified_at IS NOT NULL
            LIMIT 1
        """), {"tenant": tenant, "cli": cli})).mappings().first()
        dno = bool((await db.execute(text("""
            SELECT 1 FROM dno_numbers WHERE e164_number=:cli AND active=TRUE
        """), {"cli": cli})).scalar_one_or_none())
        identity = issue_outbound_identity(
            cli=cli,
            owner_id=tenant,
            verified_owner_id=str(row["tenant_id"]) if row else None,
            dno=dno,
            attestation=str(payload.get("attestation", "A")),
        )
        return {"valid": True, "cli": identity.cli, "attestation": identity.attestation,
                "identity_header": identity.identity_header,
                "asserted_identity": identity.asserted_identity, "dno": False}
    except (ValueError, VirtualPhoneError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/v1/virtual-phone/proxy-sessions")
async def create_virtual_proxy(payload: dict, tenant: str = Depends(require_api_key), db: AsyncSession = Depends(get_db)):
    try:
        did = normalize_e164(str(payload.get("virtual_proxy_did", "")))
        row = (await db.execute(text("""
            SELECT 1 FROM number_pool
            WHERE tenant_id=CAST(:tenant AS uuid)
              AND e164_number=:did
              AND status='ACTIVE'
              AND verified_at IS NOT NULL
            LIMIT 1
        """), {"tenant": tenant, "did": did})).scalar_one_or_none()
        if not row:
            raise VirtualPhoneError("virtual_proxy_did must be an owned verified number")
        await db.commit()
        session = create_proxy_session(
            caller_uri=str(payload.get("caller_uri", "")),
            callee_e164=str(payload.get("callee_e164", "")),
            virtual_proxy_did=did,
            owner_id=tenant,
            ttl_seconds=int(payload.get("ttl_seconds", 3600)),
        )
        async with db.begin():
            await db.execute(text("""
                INSERT INTO virtual_proxy_sessions(
                    id, tenant_id, caller_uri, callee_e164, virtual_proxy_did, expires_at
                ) VALUES(CAST(:id AS uuid), CAST(:tenant AS uuid), :caller_uri, :callee,
                        :did, to_timestamp(:expires_at))
            """), {
                "id": session.session_id,
                "tenant": tenant,
                "caller_uri": session.caller_uri,
                "callee": session.callee_e164,
                "did": session.virtual_proxy_did,
                "expires_at": session.expires_at,
            })
        return session.__dict__
    except (ValueError, VirtualPhoneError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/internal/virtual-phone/callback/{session_id}")
async def resolve_virtual_callback(session_id: str, payload: dict, tenant: str = Depends(require_api_key), db: AsyncSession = Depends(get_db)):
    row = (await db.execute(text("""
        SELECT id, caller_uri, callee_e164, virtual_proxy_did, expires_at, status
        FROM virtual_proxy_sessions
        WHERE id=CAST(:id AS uuid) AND tenant_id=CAST(:tenant AS uuid)
    """), {"id": session_id, "tenant": tenant})).mappings().first()
    if not row:
        raise HTTPException(404, "proxy session not found")
    try:
        session = ProxySession(
            session_id=session_id,
            caller_uri=row["caller_uri"],
            callee_e164=row["callee_e164"],
            virtual_proxy_did=row["virtual_proxy_did"],
            owner_id=tenant,
            expires_at=int(row["expires_at"].timestamp()),
            status=row["status"],
        )
        result = resolve_proxy_callback(session, target_e164=str(payload.get("target_e164", row["callee_e164"])))
        result["session_id"] = session_id
        return result
    except (ValueError, VirtualPhoneError) as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/v1/virtual-phone/email/reverse-alias")
async def create_reverse_email_alias_endpoint(payload: dict, tenant: str = Depends(require_api_key), db: AsyncSession = Depends(get_db)):
    try:
        contact_email = str(payload.get("contact_email", ""))
        alias = generate_reverse_alias(
            owner_id=tenant,
            contact_email=contact_email,
            secret=reveal_secret(settings.internal_callback_secret).encode(),
        )
        owner_alias = str(payload.get("owner_alias", ""))
        async with db.begin():
            await db.execute(text("""
                INSERT INTO reverse_email_aliases(tenant_id, owner_alias, contact_email, reverse_alias)
                VALUES(CAST(:tenant AS uuid), :owner_alias, :contact_email, :reverse_alias)
                ON CONFLICT (tenant_id, owner_alias, contact_email)
                DO UPDATE SET active=TRUE
            """), {
                "tenant": tenant, "owner_alias": owner_alias,
                "contact_email": contact_email, "reverse_alias": alias,
            })
        return {"reverse_alias": alias, "active": True}
    except (ValueError, VirtualPhoneError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/v1/virtual-phone/email/resolve-reverse-alias")
async def resolve_reverse_email_alias(payload: dict, tenant: str = Depends(require_api_key), db: AsyncSession = Depends(get_db)):
    reverse_alias = str(payload.get("reverse_alias", "")).strip().lower()
    if not reverse_alias.startswith("ra+") or "@" not in reverse_alias:
        raise HTTPException(422, "invalid reverse alias")
    row = (await db.execute(text("""
        SELECT owner_alias, contact_email, active
        FROM reverse_email_aliases
        WHERE tenant_id=CAST(:tenant AS uuid) AND reverse_alias=:reverse_alias
    """), {"tenant": tenant, "reverse_alias": reverse_alias})).mappings().first()
    if not row or not row["active"]:
        raise HTTPException(404, "reverse alias not found or inactive")
    return {
        "reverse_alias": reverse_alias,
        "owner_alias": row["owner_alias"],
        "contact_email": row["contact_email"],
        "active": True,
    }


@app.post("/v1/virtual-phone/calls")
async def create_virtual_call(payload: dict, tenant: str = Depends(require_api_key), db: AsyncSession = Depends(get_db)):
    call_id = str(payload.get("call_id") or uuid.uuid4())
    try:
        state = transition_call(CallState.IDLE, "dial")
        async with db.begin():
            await db.execute(text("""
                INSERT INTO virtual_call_session_logs(tenant_id, call_id, caller, callee_alias, state)
                VALUES(CAST(:tenant AS uuid), :call_id, :caller, :callee_alias, :state)
            """), {
                "tenant": tenant, "call_id": call_id,
                "caller": str(payload.get("caller", "")),
                "callee_alias": str(payload.get("callee_alias", "")),
                "state": state.value,
            })
        return {"call_id": call_id, "state": state.value}
    except (ValueError, VirtualPhoneError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/v1/virtual-phone/calls/{call_id}/transition")
async def transition_virtual_call(call_id: str, payload: dict, tenant: str = Depends(require_api_key), db: AsyncSession = Depends(get_db)):
    event = str(payload.get("event", ""))
    row = (await db.execute(text("""
        SELECT state FROM virtual_call_session_logs
        WHERE tenant_id=CAST(:tenant AS uuid) AND call_id=:call_id
    """), {"tenant": tenant, "call_id": call_id})).scalar_one_or_none()
    if not row:
        raise HTTPException(404, "call session not found")
    try:
        next_state = transition_call(CallState(str(row)), event)
        await db.commit()
        async with db.begin():
            await db.execute(text("""
                UPDATE virtual_call_session_logs SET state=:state, updated_at=now()
                WHERE tenant_id=CAST(:tenant AS uuid) AND call_id=:call_id
            """), {"tenant": tenant, "call_id": call_id, "state": next_state.value})
        return {"call_id": call_id, "state": next_state.value}
    except VirtualPhoneError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/v1/sip/route")
async def route_sip_session(payload: dict, tenant: str = Depends(require_api_key), db: AsyncSession = Depends(get_db)):
    """Resolve an inbound/outbound SIP route with verified CLI ownership."""
    try:
        request = SipRoutingRequest(
            caller=str(payload.get("caller", "")),
            callee_alias=str(payload.get("callee_alias", "")),
            call_id=str(payload.get("call_id", "")),
            direction=str(payload.get("direction", "INBOUND")),
            desired_outbound_cli=(str(payload["desired_outbound_cli"]) if payload.get("desired_outbound_cli") else None),
        )
        result = await db.execute(text("""
            SELECT alias_pattern,e164_number,target_uri,tenant_id,status,verified_at,
                   capabilities, '{}'::jsonb AS metadata_config
            FROM virtual_numbers
            WHERE tenant_id=CAST(:tenant AS uuid) AND status='ACTIVE'
        """), {"tenant": tenant})
        records: dict[str, SipRouteRecord] = {}
        for row in result.mappings().all():
            record = SipRouteRecord(
                alias=str(row["alias_pattern"]),
                e164_number=row["e164_number"],
                target_uri=str(row["target_uri"] or ""),
                owner_id=tenant,
                verified=row["verified_at"] is not None,
                metadata_config=dict(row["metadata_config"] or {}),
            )
            records[record.alias] = record
            if record.e164_number:
                records[record.e164_number] = record
        dno_result = await db.execute(text("SELECT e164_number FROM dno_numbers WHERE active=TRUE"))
        dno_numbers = {str(row[0]) for row in dno_result.all()}
        for key, record in list(records.items()):
            if record.e164_number in dno_numbers:
                records[key] = SipRouteRecord(**{**record.__dict__, "dno_protected": True})

        class Repository:
            def resolve(self, identifier):
                return records.get(identifier) or records.get(identifier.strip())

            def owned_cli(self, owner_id, identifier):
                row = self.resolve(identifier)
                return row if row and row.owner_id == owner_id else None

        response = SipRoutingUseCase(Repository()).execute(request)
        return response.__dict__
    except SipRouteError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/v1/voice/enum/resolve")
async def resolve_enum_endpoint(payload: dict, tenant: str = Depends(require_api_key)):
    del tenant
    try:
        return {"e164": str(payload.get("e164", "")), "sip_uri": resolve_enum_route(str(payload.get("e164", "")), domain=str(payload.get("domain", "gowm-x.internal"))), "public_dns_lookup": False}
    except (ValueError, VirtualPhoneError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/v1/security/crypto-capabilities")
async def crypto_capabilities(tenant: str = Depends(require_api_key)):
    del tenant
    return {"capabilities": [item.__dict__ for item in list_crypto_capabilities()]}


@app.get("/v1/cisza/capabilities")
async def cisza_capabilities(tenant: str = Depends(require_api_key)):
    del tenant
    return CiszaBridge().capabilities()


@app.post("/v1/cisza/messages/handoff")
async def cisza_message_handoff(payload: dict, tenant: str = Depends(require_api_key)):
    del tenant
    try:
        envelope = create_envelope(
            conversation_id=str(payload.get("conversation_id", "")),
            recipient_key_id=str(payload.get("recipient_key_id", "")),
            ciphertext_b64=str(payload.get("ciphertext_b64", "")),
            algorithm=str(payload.get("algorithm", "simplex-opaque")),
        )
        return CiszaBridge().handoff(envelope)
    except CiszaBridgeError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/v1/ai/providers", response_model=AIProviderOut, status_code=201)
async def create_ai_provider(payload: AIProviderCreate, db: AsyncSession = Depends(get_db), tenant: str = Depends(require_api_key)):
    try:
        base_url = validate_provider_url(payload.base_url)
        provider_id = str(uuid.uuid4())
        api_key = payload.api_key.get_secret_value()
        ciphertext = encrypt_provider_key(api_key, context=f"ai-provider:{tenant}:{provider_id}")
        fingerprint = provider_key_fingerprint(api_key)
        async with db.begin():
            await db.execute(
                text("""
                    INSERT INTO ai_provider_credentials(
                        id, tenant_id, provider_key, display_name, base_url,
                        api_key_ciphertext, key_fingerprint, source_repository, capabilities
                    ) VALUES(CAST(:id AS uuid), CAST(:tenant AS uuid), :provider_key, :display_name, :base_url,
                             :ciphertext, :fingerprint, :source_repository, CAST(:capabilities AS jsonb))
                    """),
                {
                    "id": provider_id,
                    "tenant": tenant,
                    "provider_key": payload.provider_key,
                    "display_name": payload.display_name,
                    "base_url": base_url,
                    "ciphertext": ciphertext,
                    "fingerprint": fingerprint,
                    "source_repository": payload.source_repository,
                    "capabilities": json.dumps(payload.capabilities, ensure_ascii=False),
                },
            )
            row = (await db.execute(text("""
                SELECT id, provider_key, display_name, base_url, source_repository,
                       capabilities, key_fingerprint, enabled, created_at
                FROM ai_provider_credentials
                WHERE id=CAST(:id AS uuid) AND tenant_id=CAST(:tenant AS uuid)
            """), {"id": provider_id, "tenant": tenant})).mappings().one()
        return AIProviderOut.model_validate(dict(row))
    except AICredentialError as exc:
        raise HTTPException(422, str(exc)) from exc
    except AIControlPlaneError as exc:
        raise HTTPException(422, str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(409, "AI provider already exists for this tenant") from exc


@app.get("/v1/ai/providers", response_model=list[AIProviderOut])
async def list_ai_providers(db: AsyncSession = Depends(get_db), tenant: str = Depends(require_api_key)):
    rows = (await db.execute(text("""
        SELECT id, provider_key, display_name, base_url, source_repository,
               capabilities, key_fingerprint, enabled, created_at
        FROM ai_provider_credentials
        WHERE tenant_id=CAST(:tenant AS uuid)
        ORDER BY created_at DESC
    """), {"tenant": tenant})).mappings().all()
    return [AIProviderOut.model_validate(dict(row)) for row in rows]


@app.post("/v1/ai/models", response_model=GGUFModelOut, status_code=201)
async def create_ai_model(payload: GGUFModelCreate, db: AsyncSession = Depends(get_db), tenant: str = Depends(require_api_key)):
    try:
        repo_id, filename, revision = validate_hf_model(payload.repo_id, payload.filename, payload.revision)
        model_uuid = str(uuid.uuid4())
        async with db.begin():
            if payload.provider_id:
                provider = await db.execute(text("""
                    SELECT id FROM ai_provider_credentials
                    WHERE id=CAST(:provider AS uuid) AND tenant_id=CAST(:tenant AS uuid)
                """), {"provider": str(payload.provider_id), "tenant": tenant})
                if provider.scalar_one_or_none() is None:
                    raise HTTPException(404, "AI provider not found")
            await db.execute(text("""
                INSERT INTO ai_model_catalog(
                    id, tenant_id, provider_id, model_id, repo_id, filename, revision,
                    tasks, priority, expected_sha256, metadata
                ) VALUES(CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:provider AS uuid), :model_id,
                         :repo_id, :filename, :revision, CAST(:tasks AS jsonb), :priority,
                         :expected_sha256, CAST(:metadata AS jsonb))
            """), {
                "id": model_uuid,
                "tenant": tenant,
                "provider": str(payload.provider_id) if payload.provider_id else None,
                "model_id": payload.model_id,
                "repo_id": repo_id,
                "filename": filename,
                "revision": revision,
                "tasks": json.dumps(payload.tasks, ensure_ascii=False),
                "priority": payload.priority,
                "expected_sha256": payload.expected_sha256,
                "metadata": json.dumps(payload.metadata, ensure_ascii=False),
            })
            row = (await db.execute(text("""
                SELECT id, provider_id, model_id, repo_id, filename, revision, format,
                       tasks, priority, expected_sha256, actual_sha256, size_bytes,
                       status, local_path, created_at
                FROM ai_model_catalog
                WHERE id=CAST(:id AS uuid) AND tenant_id=CAST(:tenant AS uuid)
            """), {"id": model_uuid, "tenant": tenant})).mappings().one()
        return GGUFModelOut.model_validate(dict(row))
    except AIControlPlaneError as exc:
        raise HTTPException(422, str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(409, "GGUF model already exists for this tenant") from exc


@app.get("/v1/ai/models", response_model=list[GGUFModelOut])
async def list_ai_models(db: AsyncSession = Depends(get_db), tenant: str = Depends(require_api_key)):
    rows = (await db.execute(text("""
        SELECT id, provider_id, model_id, repo_id, filename, revision, format,
               tasks, priority, expected_sha256, actual_sha256, size_bytes,
               status, local_path, created_at
        FROM ai_model_catalog
        WHERE tenant_id=CAST(:tenant AS uuid)
        ORDER BY priority DESC, created_at DESC
    """), {"tenant": tenant})).mappings().all()
    return [GGUFModelOut.model_validate(dict(row)) for row in rows]


@app.post("/v1/ai/models/{model_id}/download", response_model=GGUFModelOut)
async def download_ai_model(model_id: uuid.UUID, db: AsyncSession = Depends(get_db), tenant: str = Depends(require_api_key)):
    row = (await db.execute(text("""
        SELECT m.*, p.api_key_ciphertext
        FROM ai_model_catalog m
        LEFT JOIN ai_provider_credentials p ON p.id=m.provider_id AND p.tenant_id=m.tenant_id
        WHERE m.id=:model_id AND m.tenant_id=CAST(:tenant AS uuid)
    """), {"model_id": model_id, "tenant": tenant})).mappings().first()
    if not row:
        raise HTTPException(404, "GGUF model not found")
    token = None
    if row["api_key_ciphertext"]:
        try:
            token = decrypt_provider_key(bytes(row["api_key_ciphertext"]), context=f"ai-provider:{tenant}:{row['provider_id']}")
        except AICredentialError as exc:
            raise HTTPException(503, str(exc)) from exc
    try:
        await db.rollback()
        async with db.begin():
            await db.execute(text("""
                UPDATE ai_model_catalog SET status='DOWNLOADING', updated_at=now()
                WHERE id=:model_id AND tenant_id=CAST(:tenant AS uuid)
            """), {"model_id": model_id, "tenant": tenant})
        result = await download_hf_gguf(
            model_id=str(model_id),
            repo_id=row["repo_id"],
            filename=row["filename"],
            revision=row["revision"],
            token=token,
            expected_sha256=row["expected_sha256"],
        )
        async with db.begin():
            await db.execute(text("""
                UPDATE ai_model_catalog
                SET status='READY', actual_sha256=:sha256, size_bytes=:size_bytes,
                    local_path=:local_path, updated_at=now()
                WHERE id=:model_id AND tenant_id=CAST(:tenant AS uuid)
            """), {"model_id": model_id, "tenant": tenant, "sha256": result["sha256"], "size_bytes": result["bytes"], "local_path": result["path"]})
    except AIControlPlaneError as exc:
        async with db.begin():
            await db.execute(text("""UPDATE ai_model_catalog SET status='FAILED', updated_at=now() WHERE id=:model_id AND tenant_id=CAST(:tenant AS uuid)"""), {"model_id": model_id, "tenant": tenant})
        raise HTTPException(422, str(exc)) from exc
    row = (await db.execute(text("""
        SELECT id, provider_id, model_id, repo_id, filename, revision, format,
               tasks, priority, expected_sha256, actual_sha256, size_bytes,
               status, local_path, created_at
        FROM ai_model_catalog WHERE id=:model_id AND tenant_id=CAST(:tenant AS uuid)
    """), {"model_id": model_id, "tenant": tenant})).mappings().one()
    return GGUFModelOut.model_validate(dict(row))


@app.post("/v1/ai/models/{model_id}/upload", response_model=GGUFModelOut)
async def upload_ai_model(model_id: uuid.UUID, file: UploadFile = File(...), db: AsyncSession = Depends(get_db), tenant: str = Depends(require_api_key)):
    row = (await db.execute(text("""
        SELECT id, filename, expected_sha256
        FROM ai_model_catalog
        WHERE id=:model_id AND tenant_id=CAST(:tenant AS uuid)
    """), {"model_id": model_id, "tenant": tenant})).mappings().first()
    if not row:
        raise HTTPException(404, "GGUF model not found")
    uploaded_name = (file.filename or "").replace("\\", "/")
    path = Path(uploaded_name)
    if not uploaded_name.lower().endswith(".gguf") or path.name != uploaded_name.split("/")[-1] or ".." in path.parts:
        raise HTTPException(422, "Only a safe .gguf filename is accepted")
    try:
        target = safe_model_path(str(model_id), uploaded_name)
    except AIControlPlaneError as exc:
        raise HTTPException(422, str(exc)) from exc
    temporary = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    total = 0
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with temporary.open("wb") as stream:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > settings.ai_model_max_bytes:
                    raise HTTPException(413, "GGUF file exceeds AI_MODEL_MAX_BYTES")
                digest.update(chunk)
                stream.write(chunk)
        actual = digest.hexdigest()
        if row["expected_sha256"] and actual != row["expected_sha256"]:
            raise HTTPException(422, "uploaded GGUF SHA-256 does not match expected_sha256")
        temporary.replace(target)
        await db.rollback()
        async with db.begin():
            await db.execute(text("""
                UPDATE ai_model_catalog
                SET filename=:filename, status='READY', actual_sha256=:sha256,
                    size_bytes=:size_bytes, local_path=:local_path, updated_at=now()
                WHERE id=:model_id AND tenant_id=CAST(:tenant AS uuid)
            """), {"filename": uploaded_name, "sha256": actual, "size_bytes": total, "local_path": str(target), "model_id": model_id, "tenant": tenant})
    finally:
        temporary.unlink(missing_ok=True)
        await file.close()
    result = (await db.execute(text("""
        SELECT id, provider_id, model_id, repo_id, filename, revision, format,
               tasks, priority, expected_sha256, actual_sha256, size_bytes,
               status, local_path, created_at
        FROM ai_model_catalog WHERE id=:model_id AND tenant_id=CAST(:tenant AS uuid)
    """), {"model_id": model_id, "tenant": tenant})).mappings().one()
    return GGUFModelOut.model_validate(dict(result))


@app.post("/v1/ai/route")
async def route_ai_model(payload: AIRouteRequest, db: AsyncSession = Depends(get_db), tenant: str = Depends(require_api_key)):
    rows = (await db.execute(text("""
        SELECT id, model_id, repo_id, filename, format, tasks, priority, status,
               (status='READY') AS enabled
        FROM ai_model_catalog
        WHERE tenant_id=CAST(:tenant AS uuid)
    """), {"tenant": tenant})).mappings().all()
    try:
        selected = choose_model([dict(row) for row in rows], task=payload.task, required_format=payload.required_format)
    except AIControlPlaneError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"route": selected, "dispatchable": False, "reason": "model runtime adapter must be explicitly configured"}


@app.post("/v1/ai/agent/plan")
async def plan_ai_agent(payload: AIAgentPlanRequest, db: AsyncSession = Depends(get_db), tenant: str = Depends(require_api_key)):
    rows = (await db.execute(text("""
        SELECT id, model_id, repo_id, filename, format, tasks, priority, status,
               (status='READY') AS enabled
        FROM ai_model_catalog WHERE tenant_id=CAST(:tenant AS uuid)
    """), {"tenant": tenant})).mappings().all()
    try:
        selected = choose_model([dict(row) for row in rows], task=payload.preferred_task)
    except AIControlPlaneError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {
        "agent": "omni-agent",
        "task": payload.task,
        "selected_model": selected,
        "dry_run": payload.dry_run,
        "execution_enabled": False,
        "allowed_tools": ["sms.read", "sms.send", "voice.read", "models.read"],
        "requires_explicit_dispatch_adapter": True,
    }


@app.post("/v1/ai/agent/chat")
async def chat_ai_agent(payload: AIChatRequest, db: AsyncSession = Depends(get_db), tenant: str = Depends(require_api_key)):
    query = """
        SELECT m.id, m.model_id, m.repo_id, m.format, m.tasks, m.priority, m.status, p.id AS provider_id,
               p.provider_key, p.base_url, p.api_key_ciphertext
        FROM ai_model_catalog m
        JOIN ai_provider_credentials p ON p.id=m.provider_id AND p.tenant_id=m.tenant_id
        WHERE m.tenant_id=CAST(:tenant AS uuid) AND m.status='READY' AND p.enabled=TRUE
    """
    params: dict[str, object] = {"tenant": tenant}
    if payload.model_id:
        query += " AND m.id=:model_id"
        params["model_id"] = payload.model_id
    rows = (await db.execute(text(query), params)).mappings().all()
    try:
        selected = choose_model([dict(row) for row in rows], task=payload.task)
    except AIControlPlaneError as exc:
        raise HTTPException(503, str(exc)) from exc
    selected_id = str(selected["id"])
    row = next(item for item in rows if str(item["id"]) == selected_id)
    try:
        provider_key = decrypt_provider_key(bytes(row["api_key_ciphertext"]), context=f"ai-provider:{tenant}:{row['provider_id']}")
        base_url = validate_provider_url(row["base_url"])
    except (AICredentialError, AIControlPlaneError) as exc:
        raise HTTPException(503, str(exc)) from exc
    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=httpx.Timeout(30.0, connect=5.0)) as client:
            response = await client.post(
                base_url + "/chat/completions",
                headers={"Authorization": f"Bearer {provider_key}", "Content-Type": "application/json"},
                json={
                    "model": row["model_id"],
                    "messages": payload.messages,
                    "temperature": payload.temperature,
                    "max_tokens": payload.max_tokens,
                    "stream": False,
                },
            )
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "AI provider timed out") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "AI provider transport failed") from exc
    if response.status_code < 200 or response.status_code >= 300:
        raise HTTPException(502, f"AI provider returned HTTP {response.status_code}")
    try:
        body = response.json()
        content = body["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(502, "AI provider returned an invalid chat response") from exc
    return {
        "agent": "omni-agent",
        "route": {"model_id": row["model_id"], "provider_key": row["provider_key"], "task": payload.task},
        "content": content,
        "usage": body.get("usage"),
        "tools_executed": [],
        "execution_enabled": True,
    }


@app.get("/v1/runtime/privileged")
async def privileged_runtime_status(tenant: str = Depends(require_api_key)):
    del tenant
    # The socket client is blocking by design; keep it outside the event loop.
    return await asyncio.to_thread(privileged_runtime.probe)


@app.get("/health/ready")
async def health_ready(db:AsyncSession=Depends(get_db)):
    await db.execute(text("SELECT 1"))
    await get_redis().ping()
    return {"status":"ready","sms_mode":settings.jasmin_mode,"voice_mode":settings.freeswitch_mode}

@app.post("/v1/sms/send")
async def send_sms(payload:SendSmsRequest,request:Request,tenant:str=Depends(require_api_key),
                   idem:str|None=Header(default=None,alias="Idempotency-Key"),
                   db:AsyncSession=Depends(get_db)):
    try:
        check_geo_fencing(payload.to)
    except SecurityError as exc:
        raise HTTPException(403,str(exc)) from exc
    if not idem or len(idem)>128:
        raise HTTPException(400,"Valid Idempotency-Key is required")
    if payload.pool_strategy==PoolStrategy.pinned_number_id and not payload.pinned_number_id:
        raise HTTPException(422,"pinned_number_id is required")
    try:
        validate_polish_sms_content(payload.body)
    except HTTPException:
        raise
    if payload.webhook_url:
        try:
            await asyncio.to_thread(validate_webhook_url, payload.webhook_url)
        except SecurityError as exc:
            raise HTTPException(422,str(exc)) from exc

    calculated=calculate_segments(payload.body,payload.strip_diacritics)
    if calculated["parts_count"]>10:
        raise HTTPException(422,"SMS exceeds the 10-part safety limit")
    digest=hashlib.sha256(json.dumps(payload.model_dump(mode="json"),sort_keys=True,ensure_ascii=False).encode()).hexdigest()

    if payload.purpose.value=="MARKETING":
        consent=(await db.execute(text("""
          SELECT 1 FROM consent_registry WHERE tenant_id=:tenant AND recipient_e164=:recipient
            AND purpose='MARKETING' AND status='ACTIVE'
        """),{"tenant":tenant,"recipient":payload.to})).scalar_one_or_none()
        if not consent:
            raise HTTPException(403,"Active marketing consent is required")
    opted_out=(await db.execute(text("""
      SELECT 1 FROM opt_outs WHERE tenant_id=:tenant AND recipient_e164=:recipient
    """),{"tenant":tenant,"recipient":payload.to})).scalar_one_or_none()
    if opted_out:
        raise HTTPException(403,"Recipient has opted out")
    await db.commit()

    message_id=str(uuid.uuid4())
    thread_id=str(uuid.uuid5(uuid.NAMESPACE_URL,tenant+":"+payload.to))
    try:
        async with db.begin():
            await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))"),
                             {"k":tenant+":"+idem})
            old=(await db.execute(text("""
              SELECT request_hash,response_json,status FROM api_idempotency
              WHERE tenant_id=:tenant AND idempotency_key=:key
            """),{"tenant":tenant,"key":idem})).mappings().first()
            if old:
                if old["request_hash"]!=digest:
                    raise HTTPException(409,"Idempotency key reused with different request")
                if old["response_json"]:
                    return dict(old["response_json"])
                if old["status"] == "FAILED":
                    raise HTTPException(409,"Previous request failed; use a new Idempotency-Key")
                raise HTTPException(409,"Original request is still in progress")
            sender=await select_sender(db,tenant,payload.to,payload.pool_strategy,payload.pinned_number_id,parts_count=calculated["parts_count"])
            await db.execute(text("""
              INSERT INTO sms_messages(id,tenant_id,thread_id,direction,number_id,remote_e164,body,encoding,parts_count,agg_status)
              VALUES(:id,:tenant,:thread,'MT',:number,:recipient,:body,:encoding,:parts,'QUEUED')
            """),{"id":message_id,"tenant":tenant,"thread":thread_id,"number":sender["id"],
                  "recipient":payload.to,"body":calculated["text"],"encoding":calculated["encoding"],
                  "parts":calculated["parts_count"]})
            await db.execute(text("""
              INSERT INTO api_idempotency(tenant_id,idempotency_key,request_hash,status)
              VALUES(:tenant,:key,:hash,'IN_PROGRESS')
            """),{"tenant":tenant,"key":idem,"hash":digest})
            await db.execute(text("""
              INSERT INTO sms_outbound_outbox(message_id,tenant_id,idempotency_key,status,webhook_url)
              VALUES(:message,:tenant,:key,'BLOCKED',:webhook_url)
            """),{"message":message_id,"tenant":tenant,"key":idem,"webhook_url":payload.webhook_url})
    except HTTPException:
        raise
    except LookupError as exc:
        raise HTTPException(503,str(exc)) from exc

    try:
        client_ip=request.client.host if request.client else "unknown"
        await enforce_sms_rate_limits(tenant,client_ip,payload.to,calculated["parts_count"])
    except SecurityError as exc:
        async with db.begin():
            await db.execute(text("""
              UPDATE sms_messages
              SET agg_status='FAILED',finalized_at=now()
              WHERE id=:id AND agg_status='QUEUED'
            """),{"id":message_id})
            await db.execute(text("""
              UPDATE sms_outbound_outbox
              SET status='FAILED',last_error_code='RATE_LIMITED',completed_at=now(),updated_at=now()
              WHERE message_id=:id AND status='BLOCKED'
            """),{"id":message_id})
            await db.execute(text("""
              UPDATE api_idempotency SET status='FAILED'
              WHERE tenant_id=:tenant AND idempotency_key=:key
            """),{"tenant":tenant,"key":idem})
            await enqueue_sms_webhook(
                db,
                message_id,
                "sms.failed",
                {
                    "message_id": message_id,
                    "agg_status": "FAILED",
                    "error_code": "RATE_LIMITED",
                },
            )
        raise HTTPException(429,str(exc)) from exc

    response={"message_id":message_id,"thread_id":thread_id,"from":sender["e164_number"],
              "encoding":calculated["encoding"],"parts_count":calculated["parts_count"],
              "status":"QUEUED"}
    async with db.begin():
        promoted=await db.execute(text("""
          UPDATE sms_outbound_outbox
          SET status='PENDING',updated_at=now()
          WHERE message_id=:id AND status='BLOCKED'
        """),{"id":message_id})
        if promoted.rowcount != 1:
            raise HTTPException(409,"SMS submission could not be queued safely")
        await db.execute(text("""
          UPDATE api_idempotency
          SET status='COMPLETED',response_json=CAST(:response AS jsonb)
          WHERE tenant_id=:tenant AND idempotency_key=:key
        """),{"response":json.dumps(response),"tenant":tenant,"key":idem})
    return response

@app.get("/v1/sms/{message_id}")
async def get_sms(message_id:str,tenant:str=Depends(require_api_key),db:AsyncSession=Depends(get_db)):
    try:
        canonical_id=str(uuid.UUID(message_id))
    except (ValueError,TypeError) as exc:
        raise HTTPException(422,"Invalid message id") from exc
    message=(await db.execute(text("""
      SELECT m.id,m.thread_id,m.direction,np.e164_number AS from_number,
             m.remote_e164,m.body,m.encoding,m.parts_count,m.agg_status,
             m.created_at,m.finalized_at
      FROM sms_messages m
      JOIN number_pool np ON np.id=m.number_id AND np.tenant_id=m.tenant_id
      WHERE m.id=CAST(:id AS uuid) AND m.tenant_id=CAST(:tenant AS uuid)
    """),{"id":canonical_id,"tenant":tenant})).mappings().first()
    if not message:
        raise HTTPException(404,"Message not found")
    parts=(await db.execute(text("""
      SELECT part_seq,carrier_id,jasmin_msg_id,smsc_msg_id,dlr_state,
             network_err,submitted_at,done_at
      FROM sms_parts_dlr
      WHERE message_id=CAST(:id AS uuid)
      ORDER BY part_seq
    """),{"id":canonical_id})).mappings().all()
    return {"message":dict(message),"parts":[dict(item) for item in parts]}


@app.get("/v1/threads")
async def list_threads(
    limit:int=Query(default=100,ge=1,le=500),
    offset:int=Query(default=0,ge=0),
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    result=await db.execute(text("""
      SELECT *
      FROM (
        SELECT DISTINCT ON (m.remote_e164)
               m.remote_e164,m.thread_id,m.id AS last_message_id,
               m.body AS last_body,m.direction AS last_direction,
               m.agg_status AS last_status,m.created_at AS last_at,
               np.e164_number AS sticky_number,np.id AS sticky_number_id
        FROM sms_messages m
        LEFT JOIN sticky_sender_routes ssr
          ON ssr.tenant_id=m.tenant_id
         AND ssr.recipient_e164=m.remote_e164
        LEFT JOIN number_pool np
          ON np.id=COALESCE(ssr.number_id,m.number_id)
         AND np.tenant_id=m.tenant_id
        WHERE m.tenant_id=CAST(:tenant AS uuid)
        ORDER BY m.remote_e164,m.created_at DESC,m.id DESC
      ) conversations
      ORDER BY last_at DESC,remote_e164 ASC
      LIMIT :limit OFFSET :offset
    """),{"tenant":tenant,"limit":limit,"offset":offset})
    return [dict(row) for row in result.mappings().all()]


@app.get("/v1/threads/{remote_e164}/messages")
async def get_thread_messages(
    remote_e164:str,
    limit:int=Query(default=100,ge=1,le=500),
    offset:int=Query(default=0,ge=0),
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    recipient=normalize_e164_pl(remote_e164)
    result=await db.execute(text("""
      SELECT m.id,m.thread_id,m.direction,m.remote_e164,
             np.e164_number AS pool_number,m.body,m.encoding,m.parts_count,
             m.agg_status,m.created_at,m.finalized_at
      FROM sms_messages m
      JOIN number_pool np
        ON np.id=m.number_id AND np.tenant_id=m.tenant_id
      WHERE m.tenant_id=CAST(:tenant AS uuid)
        AND m.remote_e164=:recipient
      ORDER BY m.created_at ASC,m.id ASC
      LIMIT :limit OFFSET :offset
    """),{
        "tenant":tenant,
        "recipient":recipient,
        "limit":limit,
        "offset":offset,
    })
    return [dict(row) for row in result.mappings().all()]



@app.post("/v1/consents")
async def create_consent(
    payload:ConsentCreate,
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    if payload.purpose not in {"MARKETING","SERVICE","VOICE_RECORDING"}:
        raise HTTPException(422,"Unsupported consent purpose")
    async with db.begin():
        if payload.purpose=="MARKETING":
            suppressed=(await db.execute(text("""
              SELECT 1 FROM opt_outs
              WHERE tenant_id=CAST(:tenant AS uuid)
                AND recipient_e164=:recipient
              FOR UPDATE
            """),{
                "tenant":tenant,
                "recipient":payload.recipient_e164,
            })).scalar_one_or_none()
            if suppressed and not payload.evidence_reference:
                raise HTTPException(
                    422,
                    "Evidence reference is required to grant marketing consent after STOP",
                )
        await db.execute(text("""
          INSERT INTO consent_registry(
            tenant_id,recipient_e164,purpose,status,legal_basis,source,
            evidence_reference,withdrawn_at,withdrawn_source,
            withdrawal_evidence_reference
          )
          VALUES(
            CAST(:tenant AS uuid),:recipient,:purpose,'ACTIVE',:basis,
            :source,:evidence,NULL,NULL,NULL
          )
          ON CONFLICT(tenant_id,recipient_e164,purpose)
          DO UPDATE SET
            status='ACTIVE',
            legal_basis=EXCLUDED.legal_basis,
            source=EXCLUDED.source,
            evidence_reference=EXCLUDED.evidence_reference,
            granted_at=now(),
            withdrawn_at=NULL,
            withdrawn_source=NULL,
            withdrawal_evidence_reference=NULL
        """),{
            "tenant":tenant,
            "recipient":payload.recipient_e164,
            "purpose":payload.purpose,
            "basis":payload.legal_basis,
            "source":payload.source,
            "evidence":payload.evidence_reference,
        })
        await db.execute(text("""
          INSERT INTO consent_events(
            tenant_id,recipient_e164,purpose,event_type,legal_basis,
            source,evidence_reference
          )
          VALUES(
            CAST(:tenant AS uuid),:recipient,:purpose,'GRANTED',:basis,
            :source,:evidence
          )
        """),{
            "tenant":tenant,
            "recipient":payload.recipient_e164,
            "purpose":payload.purpose,
            "basis":payload.legal_basis,
            "source":payload.source,
            "evidence":payload.evidence_reference,
        })
        if payload.purpose=="MARKETING":
            # A fresh, evidenced marketing consent can explicitly clear a prior STOP
            # suppression; merely changing status without evidence cannot.
            await db.execute(text("""
              DELETE FROM opt_outs
              WHERE tenant_id=CAST(:tenant AS uuid)
                AND recipient_e164=:recipient
            """),{"tenant":tenant,"recipient":payload.recipient_e164})
    return {
        "status":"ACTIVE",
        "recipient":payload.recipient_e164,
        "purpose":payload.purpose,
    }


@app.post("/v1/consents/withdraw")
async def withdraw_consent(
    payload:ConsentWithdrawalRequest,
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    already_withdrawn=False
    async with db.begin():
        updated=(await db.execute(text("""
          UPDATE consent_registry
          SET status='WITHDRAWN',
              withdrawn_at=COALESCE(withdrawn_at,now()),
              withdrawn_source=COALESCE(withdrawn_source,:source),
              withdrawal_evidence_reference=COALESCE(
                withdrawal_evidence_reference,:evidence
              )
          WHERE tenant_id=CAST(:tenant AS uuid)
            AND recipient_e164=:recipient
            AND purpose=:purpose
            AND status='ACTIVE'
          RETURNING id
        """),{
            "tenant":tenant,
            "recipient":payload.recipient_e164,
            "purpose":payload.purpose,
            "source":payload.source,
            "evidence":payload.evidence_reference,
        })).first()
        if updated is not None:
            await db.execute(text("""
              INSERT INTO consent_events(
                tenant_id,recipient_e164,purpose,event_type,source,evidence_reference
              )
              VALUES(
                CAST(:tenant AS uuid),:recipient,:purpose,'WITHDRAWN',:source,:evidence
              )
            """),{
                "tenant":tenant,
                "recipient":payload.recipient_e164,
                "purpose":payload.purpose,
                "source":payload.source,
                "evidence":payload.evidence_reference,
            })
        if updated is None:
            current=(await db.execute(text("""
              SELECT status
              FROM consent_registry
              WHERE tenant_id=CAST(:tenant AS uuid)
                AND recipient_e164=:recipient
                AND purpose=:purpose
            """),{
                "tenant":tenant,
                "recipient":payload.recipient_e164,
                "purpose":payload.purpose,
            })).scalar_one_or_none()
            if current is None:
                raise HTTPException(404,"Consent record not found")
            already_withdrawn=True
    return {
        "status":"WITHDRAWN",
        "recipient":payload.recipient_e164,
        "purpose":payload.purpose,
        "already_withdrawn":already_withdrawn,
    }



@app.get("/v1/consents/{recipient_e164}/history")
async def get_consent_history(
    recipient_e164:str,
    limit:int=Query(default=100,ge=1,le=500),
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    recipient=normalize_e164_pl(recipient_e164)
    rows=await db.execute(text("""
      SELECT id,purpose,event_type,legal_basis,source,evidence_reference,occurred_at
      FROM consent_events
      WHERE tenant_id=CAST(:tenant AS uuid)
        AND recipient_e164=:recipient
      ORDER BY occurred_at DESC,id DESC
      LIMIT :limit
    """),{
        "tenant":tenant,
        "recipient":recipient,
        "limit":limit,
    })
    return [dict(row) for row in rows.mappings().all()]



@app.post("/v1/gateways/devices",response_model=GatewayDeviceOut,status_code=201)
async def create_gateway_device(
    payload:GatewayDeviceCreateRequest,
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    try:
        result=await gateway_device_registry.create_device(
            db,
            tenant_id=tenant,
            display_name=payload.display_name,
            api_mode=payload.api_mode,
            api_base_url=payload.api_base_url,
            auth_username=payload.auth_username,
            auth_password=payload.auth_password.get_secret_value(),
            webhook_signing_key=payload.webhook_signing_key.get_secret_value(),
            provider_device_id=payload.provider_device_id,
        )
    except (ValueError,LookupError) as exc:
        raise HTTPException(422,str(exc)) from exc
    return GatewayDeviceOut.model_validate(result)


@app.get("/v1/gateways/devices")
async def list_gateway_devices(
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    return await gateway_device_registry.list_devices(db,tenant_id=tenant)


@app.get("/v1/gateways/sims",response_model=list[GatewaySimOut])
async def list_gateway_sims(
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    rows=await gateway_device_registry.list_sims(db,tenant_id=tenant)
    return [GatewaySimOut.model_validate(row) for row in rows]


@app.patch("/v1/gateways/devices/{device_id}/status")
async def update_gateway_device_status(
    device_id:uuid.UUID,
    payload:GatewayDeviceStatusRequest,
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    async with db.begin():
        current=(await db.execute(text("""
          SELECT id,status
          FROM gateway_devices
          WHERE id=CAST(:device AS uuid)
            AND tenant_id=CAST(:tenant AS uuid)
          FOR UPDATE
        """),{"device":str(device_id),"tenant":tenant})).mappings().first()
        if current is None:
            raise HTTPException(404,"Android device was not found")
        await db.execute(text("""
          UPDATE gateway_devices
          SET status=:status,
              last_error_code=CASE
                WHEN :status='PENDING' THEN 'MANUAL_REVALIDATION_REQUIRED'
                ELSE 'MANUALLY_QUARANTINED'
              END,
              updated_at=now()
          WHERE id=CAST(:device AS uuid)
        """),{"device":str(device_id),"status":payload.status})
        if payload.status in {"QUARANTINE","DISABLED"}:
            sim_status="QUARANTINE" if payload.status=="QUARANTINE" else "DISABLED"
            await db.execute(text("""
              UPDATE gateway_sims
              SET status=:sim_status,updated_at=now()
              WHERE gateway_device_id=CAST(:device AS uuid)
            """),{"device":str(device_id),"sim_status":sim_status})
            number_status="DISABLED" if payload.status=="DISABLED" else "QUARANTINE"
            await db.execute(text("""
              UPDATE number_pool
              SET status=:number_status
              WHERE gateway_sim_id IN (
                SELECT id FROM gateway_sims
                WHERE gateway_device_id=CAST(:device AS uuid)
              )
            """),{"device":str(device_id),"number_status":number_status})
    await publish_ws_best_effort(
        tenant,
        {
            "type":"gateway.device_status",
            "device_id":str(device_id),
            "status":payload.status,
        },
    )
    return {"id":str(device_id),"status":payload.status}


@app.patch("/v1/gateways/sims/{sim_id}/status")
async def update_gateway_sim_status(
    sim_id:uuid.UUID,
    payload:GatewaySimStatusRequest,
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    async with db.begin():
        owner=(await db.execute(text("""
          SELECT gateway_device_id
          FROM gateway_sims
          WHERE id=CAST(:sim AS uuid)
            AND tenant_id=CAST(:tenant AS uuid)
        """),{"sim":str(sim_id),"tenant":tenant})).mappings().first()
        if owner is None:
            raise HTTPException(404,"Android SIM was not found")

        device=(await db.execute(text("""
          SELECT id,status
          FROM gateway_devices
          WHERE id=CAST(:device AS uuid)
            AND tenant_id=CAST(:tenant AS uuid)
          FOR SHARE
        """),{
            "device":str(owner["gateway_device_id"]),
            "tenant":tenant,
        })).mappings().first()
        if device is None:
            raise HTTPException(404,"Android device was not found")

        current=(await db.execute(text("""
          SELECT s.id,s.status AS sim_status,
                 n.id AS number_id,n.status AS number_status,n.verified_at
          FROM gateway_sims s
          LEFT JOIN number_pool n ON n.gateway_sim_id=s.id
          WHERE s.id=CAST(:sim AS uuid)
            AND s.tenant_id=CAST(:tenant AS uuid)
          FOR UPDATE OF s
        """),{"sim":str(sim_id),"tenant":tenant})).mappings().first()
        if current is None:
            raise HTTPException(404,"Android SIM was not found")
        if payload.status=="ACTIVE":
            if device["status"]!="ONLINE":
                raise HTTPException(409,"The Android device must be ONLINE before SIM activation")
            if current["number_id"] is not None and current["verified_at"] is None:
                raise HTTPException(409,"The mapped E.164 number must be re-verified after SIM changes")
            if current["number_status"]=="DISABLED":
                raise HTTPException(409,"The mapped number is DISABLED")

        await db.execute(text("""
          UPDATE gateway_sims
          SET status=:status,updated_at=now()
          WHERE id=CAST(:sim AS uuid)
            AND tenant_id=CAST(:tenant AS uuid)
        """),{
            "sim":str(sim_id),
            "tenant":tenant,
            "status":payload.status,
        })
        if payload.status in {"QUARANTINE","DISABLED","OFFLINE"}:
            number_status="DISABLED" if payload.status=="DISABLED" else "QUARANTINE"
            await db.execute(text("""
              UPDATE number_pool
              SET status=:number_status
              WHERE gateway_sim_id=CAST(:sim AS uuid)
                AND tenant_id=CAST(:tenant AS uuid)
            """),{
                "sim":str(sim_id),
                "tenant":tenant,
                "number_status":number_status,
            })
    await publish_ws_best_effort(
        tenant,
        {
            "type":"gateway.sim_status",
            "sim_id":str(sim_id),
            "status":payload.status,
        },
    )
    return {"id":str(sim_id),"status":payload.status}


@app.patch("/v1/gateways/sims/{sim_id}/pricing")
async def update_gateway_sim_pricing(
    sim_id:uuid.UUID,
    payload:GatewaySimPricingRequest,
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    updates=payload.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(422,"At least one SIM pricing or capacity field is required")
    async with db.begin():
        current=(await db.execute(text("""
          SELECT id FROM gateway_sims
          WHERE id=CAST(:sim AS uuid) AND tenant_id=CAST(:tenant AS uuid)
          FOR UPDATE
        """),{"sim":str(sim_id),"tenant":tenant})).scalar_one_or_none()
        if current is None:
            raise HTTPException(404,"Android SIM was not found")
        assignments=[]
        params={"sim":str(sim_id),"tenant":tenant}
        for field,value in updates.items():
            assignments.append(f"{field}=:{field}")
            params[field]=value
        await db.execute(
            text(
                "UPDATE gateway_sims SET "+", ".join(assignments)+
                ",updated_at=now() WHERE id=CAST(:sim AS uuid) AND tenant_id=CAST(:tenant AS uuid)"
            ),
            params,
        )
    return {"id":str(sim_id),"updated_fields":sorted(updates)}


@app.put("/v1/gateways/pricing")
async def update_gateway_tenant_pricing(
    payload:GatewayTenantPricingRequest,
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    async with db.begin():
        await db.execute(text("""
          INSERT INTO gateway_tenant_pricing(
            tenant_id,sms_charge_micropln,voice_minute_charge_micropln,updated_at
          )
          VALUES(CAST(:tenant AS uuid),:sms,:voice,now())
          ON CONFLICT(tenant_id)
          DO UPDATE SET sms_charge_micropln=EXCLUDED.sms_charge_micropln,
                        voice_minute_charge_micropln=EXCLUDED.voice_minute_charge_micropln,
                        updated_at=now()
        """),{
            "tenant":tenant,
            "sms":payload.sms_charge_micropln,
            "voice":payload.voice_minute_charge_micropln,
        })
    return {
        "sms_charge_micropln":payload.sms_charge_micropln,
        "voice_minute_charge_micropln":payload.voice_minute_charge_micropln,
        "currency":"PLN",
    }


@app.post("/v1/gateways/costs")
async def create_gateway_cost_entry(
    payload:GatewayCostCreateRequest,
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    if payload.gateway_device_id is not None:
        exists=(await db.execute(text("""
          SELECT 1 FROM gateway_devices
          WHERE id=CAST(:device AS uuid) AND tenant_id=CAST(:tenant AS uuid)
        """),{"device":str(payload.gateway_device_id),"tenant":tenant})).scalar_one_or_none()
        if exists is None:
            raise HTTPException(404,"Android device was not found")
    if payload.gateway_sim_id is not None:
        sim=(await db.execute(text("""
          SELECT gateway_device_id
          FROM gateway_sims
          WHERE id=CAST(:sim AS uuid) AND tenant_id=CAST(:tenant AS uuid)
        """),{"sim":str(payload.gateway_sim_id),"tenant":tenant})).scalar_one_or_none()
        if sim is None:
            raise HTTPException(404,"Android SIM was not found")
        if payload.gateway_device_id is not None and str(sim)!=str(payload.gateway_device_id):
            raise HTTPException(422,"SIM does not belong to the supplied Android device")
    await db.rollback()
    if payload.entry_type=="USER_CHARGE" and payload.direction!="CHARGE":
        raise HTTPException(422,"USER_CHARGE entries must use direction=CHARGE")
    if payload.entry_type in {"SIM_SUBSCRIPTION","DEVICE_PURCHASE","TOP_UP"} and payload.direction!="COST":
        raise HTTPException(422,"SIM, device and top-up expenses must use direction=COST")
    try:
        async with db.begin():
            result=await gateway_cost_ledger.record_manual_entry(
                db,
                tenant_id=tenant,
                entry_type=payload.entry_type,
                direction=payload.direction,
                amount_micropln=payload.amount_micropln,
                external_reference=payload.external_reference,
                gateway_device_id=str(payload.gateway_device_id) if payload.gateway_device_id else None,
                gateway_sim_id=str(payload.gateway_sim_id) if payload.gateway_sim_id else None,
                description=payload.description,
                quantity=payload.quantity,
                unit=payload.unit,
            )
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from exc
    return result


@app.get("/v1/gateways/costs")
async def list_gateway_costs(
    from_at:datetime|None=None,
    to_at:datetime|None=None,
    limit:int=Query(default=100,ge=1,le=500),
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    if from_at and to_at and from_at>to_at:
        raise HTTPException(422,"from_at must not be later than to_at")
    params={
        "tenant":tenant,
        "from_at":from_at,
        "to_at":to_at,
        "limit":limit,
    }
    rows=(await db.execute(text("""
      SELECT id,gateway_device_id,gateway_sim_id,number_id,message_id,
             entry_type,direction,amount_micropln,quantity,unit,currency,
             source,external_reference,description,occurred_at
      FROM gateway_cost_ledger
      WHERE tenant_id=CAST(:tenant AS uuid)
        AND (:from_at IS NULL OR occurred_at>=:from_at)
        AND (:to_at IS NULL OR occurred_at<=:to_at)
      ORDER BY occurred_at DESC,id DESC
      LIMIT :limit
    """),params)).mappings().all()
    totals=(await db.execute(text("""
      SELECT direction,COALESCE(SUM(amount_micropln),0) AS total_micropln
      FROM gateway_cost_ledger
      WHERE tenant_id=CAST(:tenant AS uuid)
        AND (:from_at IS NULL OR occurred_at>=:from_at)
        AND (:to_at IS NULL OR occurred_at<=:to_at)
      GROUP BY direction
    """),params)).mappings().all()
    total_map={row["direction"]:int(row["total_micropln"]) for row in totals}
    return {
        "currency":"PLN",
        "unit":"microPLN",
        "cost_micropln":total_map.get("COST",0),
        "charge_micropln":total_map.get("CHARGE",0),
        "margin_micropln":total_map.get("CHARGE",0)-total_map.get("COST",0),
        "entries":[dict(row) for row in rows],
    }


@app.get("/v1/numbers",response_model=list[NumberPoolOut])
async def list_numbers(tenant:str=Depends(require_api_key),db:AsyncSession=Depends(get_db)):
    result=await db.execute(text("""
      SELECT n.id,n.e164_number,n.carrier_id,n.smpp_cid,n.sip_trunk_id,
             n.sms_transport,n.gateway_sim_id,s.sim_number,n.capabilities,
             n.status,n.dlr_health_pct,n.daily_sms_cap,n.daily_sms_sent,
             n.verified_at,n.verification_reference
      FROM number_pool n
      LEFT JOIN gateway_sims s ON s.id=n.gateway_sim_id
      WHERE n.tenant_id=CAST(:tenant AS uuid)
      ORDER BY n.created_at ASC,n.id ASC
      LIMIT 500
    """),{"tenant":tenant})
    return [NumberPoolOut.model_validate(dict(row)) for row in result.mappings().all()]



@app.post("/v1/numbers",response_model=NumberPoolOut,status_code=201)
async def add_number(
    payload:NumberCreateRequest,
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    try:
        check_geo_fencing(payload.e164_number)
    except SecurityError as exc:
        raise HTTPException(422,str(exc)) from exc

    capabilities={
        "sms_mt":payload.sms_mt,
        "sms_mo":payload.sms_mo,
        "voice_out":payload.voice_out,
        "voice_in":payload.voice_in,
    }
    if payload.sms_transport == "ANDROID":
        sim = (await db.execute(text("""
          SELECT s.id,s.phone_number,s.status,d.status AS device_status
          FROM gateway_sims s
          JOIN gateway_devices d ON d.id=s.gateway_device_id
          WHERE s.id=CAST(:sim AS uuid)
            AND s.tenant_id=CAST(:tenant AS uuid)
            AND d.tenant_id=CAST(:tenant AS uuid)
        """),{"sim":str(payload.gateway_sim_id),"tenant":tenant})).mappings().first()
        await db.rollback()
        if sim is None:
            raise HTTPException(404,"Android SIM was not found for this tenant")
        if sim["status"] in {"QUARANTINE","DISABLED"} or sim["device_status"] in {"QUARANTINE","DISABLED"}:
            raise HTTPException(409,"Android SIM or device is quarantined or disabled")
        if sim["phone_number"] and sim["phone_number"] != payload.e164_number:
            raise HTTPException(409,"E.164 number does not match the Android SIM inventory")
    try:
        async with db.begin():
            result=await db.execute(text("""
              INSERT INTO number_pool(
                tenant_id,e164_number,carrier_id,smpp_cid,sip_trunk_id,
                sms_transport,gateway_sim_id,capabilities,daily_sms_cap,status
              )
              VALUES(
                CAST(:tenant AS uuid),:e164,:carrier,:smpp,:trunk,
                :transport,CAST(:sim AS uuid),
                CAST(:capabilities AS jsonb),:daily_cap,'QUARANTINE'
              )
              RETURNING id
            """),{
                "tenant":tenant,
                "e164":payload.e164_number,
                "carrier":payload.carrier_id,
                "smpp":payload.smpp_cid,
                "trunk":payload.sip_trunk_id,
                "transport":payload.sms_transport,
                "sim":str(payload.gateway_sim_id) if payload.gateway_sim_id else None,
                "capabilities":json.dumps(capabilities),
                "daily_cap":payload.daily_sms_cap,
            })
            number_id=result.scalar_one()
            row=(await db.execute(text("""
              SELECT n.id,n.e164_number,n.carrier_id,n.smpp_cid,n.sip_trunk_id,
                     n.sms_transport,n.gateway_sim_id,s.sim_number,
                     n.capabilities,n.status,n.dlr_health_pct,n.daily_sms_cap,
                     n.daily_sms_sent,n.verified_at,n.verification_reference
              FROM number_pool n
              LEFT JOIN gateway_sims s ON s.id=n.gateway_sim_id
              WHERE n.id=:id AND n.tenant_id=CAST(:tenant AS uuid)
            """),{"id":number_id,"tenant":tenant})).mappings().one()
    except IntegrityError as exc:
        raise HTTPException(409,"The number already exists or violates a database constraint") from exc
    return NumberPoolOut.model_validate(dict(row))



@app.patch("/v1/numbers/{number_id}/status")
async def update_number_status(
    number_id:uuid.UUID,
    payload:NumberStatusUpdate,
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    async with db.begin():
        current=(await db.execute(text("""
          SELECT n.verified_at,n.status,n.sms_transport,
                 s.status AS sim_status,d.status AS device_status
          FROM number_pool n
          LEFT JOIN gateway_sims s ON s.id=n.gateway_sim_id
          LEFT JOIN gateway_devices d ON d.id=s.gateway_device_id
          WHERE n.id=:number_id AND n.tenant_id=CAST(:tenant AS uuid)
          FOR UPDATE OF n
        """),{"number_id":str(number_id),"tenant":tenant})).mappings().first()
        if not current:
            raise HTTPException(404,"Number not found")
        if payload.status=="ACTIVE" and current["verified_at"] is None:
            raise HTTPException(409,"A number cannot be activated before operator ownership verification")
        if payload.status=="ACTIVE" and current["sms_transport"]=="ANDROID":
            if current["sim_status"]!="ACTIVE" or current["device_status"]!="ONLINE":
                raise HTTPException(409,"The mapped Android SIM and device must be ACTIVE/ONLINE before number activation")
        await db.execute(text("""
          UPDATE number_pool
          SET status=:status
          WHERE id=:number_id AND tenant_id=CAST(:tenant AS uuid)
        """),{"status":payload.status,"number_id":str(number_id),"tenant":tenant})
    return {"id":str(number_id),"status":payload.status}


@app.post("/v1/numbers/{number_id}/rotate")
async def rotate_number(number_id:str,payload:RotateNumberRequest,tenant:str=Depends(require_api_key),
                        db:AsyncSession=Depends(get_db)):
    try:
        old_number_id=uuid.UUID(number_id)
    except ValueError as exc:
        raise HTTPException(422,"Invalid number id") from exc
    try:
        async with db.begin():
            rotation=await rotate_pool_number(
                db,
                tenant,
                old_number_id,
                recipient_e164=payload.recipient_e164,
                quarantine_current=payload.quarantine_previous,
                new_number_id=payload.new_number_id,
            )
    except LookupError as exc:
        message=str(exc)
        code=404 if any(marker in message for marker in ("does not belong", "route uses", "route changed")) else 409
        raise HTTPException(code,message) from exc
    return {
        "recipient":rotation["recipient_e164"],
        "previous_number_id":rotation["rotated_from_id"],
        "number_id":rotation["rotated_to_id"],
        "from":rotation["rotated_to_e164"],
        "routes_moved":rotation["routes_moved"],
        "quarantined_previous":rotation["quarantined_old"],
    }

@app.post("/internal/jasmin/dlr")
async def jasmin_dlr(request:Request,x_jasmin_signature:str|None=Header(default=None)):
    raw=await request.body()
    if not verify_callback_signature(raw,x_jasmin_signature):
        raise HTTPException(401,"Invalid callback signature")
    try:
        payload=JasminDlr.model_validate_json(raw)
        smsc_id=normalize_smsc_id(payload.message_id)
    except Exception as exc:
        raise HTTPException(422,"Invalid DLR payload") from exc

    incoming_status=jasmin.canonical_status(payload.message_status)
    async with SessionLocal() as db:
        async with db.begin():
            matches=(await db.execute(text("""
              SELECT message_id,carrier_id,dlr_state
              FROM sms_parts_dlr
              WHERE smsc_msg_id=:id
              FOR UPDATE
            """),{"id":smsc_id})).mappings().all()
            if not matches:
                return {"ack":"unknown_message"}
            if len(matches) != 1:
                raise HTTPException(409,"Ambiguous SMSC DLR correlation; manual reconciliation required")

            previous=matches[0]
            previous_status=previous["dlr_state"]
            effective_status=resolve_dlr_transition(previous_status,incoming_status)
            status_changed = effective_status != previous_status
            await db.execute(text("""
              UPDATE sms_parts_dlr
              SET dlr_state=:status,
                  network_err=:error,
                  done_at=CASE
                    WHEN :status IN('DELIVRD','EXPIRED','UNDELIV','REJECTD','FAILED')
                    THEN COALESCE(done_at,now())
                    ELSE done_at
                  END
              WHERE carrier_id=:carrier_id
                AND smsc_msg_id=:id
                AND message_id=:message_id
            """),{
                "status":effective_status,
                "error":payload.err,
                "carrier_id":previous["carrier_id"],
                "id":smsc_id,
                "message_id":previous["message_id"],
            })

            message_id=str(previous["message_id"])
            state=await refresh_sms_aggregate(db,message_id)
            if status_changed:
                await enqueue_sms_webhook(
                    db,
                    message_id,
                    "sms.dlr",
                    {
                        "message_id":message_id,
                        "status":state["agg_status"],
                        "dlr_status":effective_status,
                    },
                )
            tenant=state["tenant_id"]
            aggregate_status=state["agg_status"]

    if status_changed:
        await publish_ws_best_effort(
            tenant,
            {
                "type":"sms.dlr",
                "message_id":message_id,
                "status":effective_status,
                "agg_status":aggregate_status,
            },
        )
    return {"ack":"accepted"}


@app.post("/internal/jasmin/native-dlr", response_class=PlainTextResponse)
async def jasmin_native_dlr(request: Request, token: str | None = None):
    """Accept Jasmin native callbacks; ACK only after the state and webhook commit."""
    supplied_tokens = request.query_params.getlist("token")
    if len(supplied_tokens) != 1 or token != supplied_tokens[0]:
        raise HTTPException(401, "Invalid Jasmin DLR callback token")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Expected form-urlencoded Jasmin callback")
    raw = await request.body()
    try:
        payload = parse_native_dlr(raw, token, reveal_secret(settings.jasmin_dlr_token))
        jasmin_id = normalize_smsc_id(payload.jasmin_id)
        smsc_id = normalize_smsc_id(payload.smsc_id) if payload.smsc_id else None
    except JasminDlrError as exc:
        status_code = 401 if "token" in str(exc).lower() else 422
        raise HTTPException(status_code, "Invalid Jasmin DLR callback") from exc
    except Exception as exc:
        raise HTTPException(422, "Invalid Jasmin DLR callback") from exc

    incoming_status = jasmin.canonical_status(payload.status)
    tenant = None
    message_id = None
    effective_status = incoming_status
    aggregate_status = None
    status_changed = False
    async with SessionLocal() as db:
        async with db.begin():
            matches = (await db.execute(text("""
              SELECT message_id, carrier_id, dlr_state
              FROM sms_parts_dlr
              WHERE jasmin_msg_id=:jasmin_id
              FOR UPDATE
            """), {"jasmin_id": jasmin_id})).mappings().all()

            if len(matches) > 1:
                raise HTTPException(
                    409,
                    "Ambiguous Jasmin DLR correlation; manual reconciliation required",
                )

            if len(matches) == 1:
                previous = matches[0]
                previous_status = previous["dlr_state"]
                effective_status = resolve_dlr_transition(previous_status, incoming_status)
                status_changed = effective_status != previous_status
                message_id = str(previous["message_id"])
                carrier_id = previous["carrier_id"]

                if smsc_id:
                    collision = (await db.execute(text("""
                      SELECT 1
                      FROM sms_parts_dlr
                      WHERE carrier_id=:carrier_id
                        AND smsc_msg_id=:smsc_id
                        AND NOT (
                            message_id=CAST(:message_id AS uuid)
                            AND jasmin_msg_id=:jasmin_id
                        )
                      FOR UPDATE
                    """), {
                        "carrier_id": carrier_id,
                        "smsc_id": smsc_id,
                        "message_id": message_id,
                        "jasmin_id": jasmin_id,
                    })).scalar_one_or_none()
                    if collision is not None:
                        raise HTTPException(
                            409,
                            "SMSC message identifier is already assigned to another message",
                        )

                await db.execute(text("""
                  UPDATE sms_parts_dlr
                  SET dlr_state=:status,
                      smsc_msg_id=COALESCE(:smsc_id,smsc_msg_id),
                      network_err=:error,
                      raw_dlr_payload=:raw,
                      done_at=CASE
                        WHEN :status IN ('DELIVRD','EXPIRED','UNDELIV','REJECTD','FAILED')
                        THEN COALESCE(done_at,now())
                        ELSE done_at
                      END
                  WHERE jasmin_msg_id=:jasmin_id
                    AND carrier_id=:carrier_id
                    AND message_id=CAST(:message_id AS uuid)
                """), {
                    "status": effective_status,
                    "smsc_id": smsc_id,
                    "error": payload.error,
                    "raw": json.dumps({
                        "id": payload.jasmin_id,
                        "id_smsc": payload.smsc_id,
                        "message_status": payload.status,
                        "level": payload.level,
                        "connector": payload.connector,
                        "err": payload.error,
                    }, separators=(",", ":"), sort_keys=True),
                    "jasmin_id": jasmin_id,
                    "carrier_id": carrier_id,
                    "message_id": message_id,
                })

                state = await refresh_sms_aggregate(db, message_id)
                tenant = state["tenant_id"]
                aggregate_status = state["agg_status"]
                if status_changed:
                    await enqueue_sms_webhook(
                        db,
                        message_id,
                        "sms.dlr",
                        {
                            "message_id": message_id,
                            "status": aggregate_status,
                            "dlr_status": effective_status,
                        },
                    )

    if not tenant or not message_id:
        # A DLR can race the /send result; return 503 so Jasmin retries later.
        raise HTTPException(503, "Jasmin message correlation is not ready; retry callback")

    if status_changed:
        await publish_ws_best_effort(
            tenant,
            {
                "type": "sms.dlr",
                "message_id": message_id,
                "status": effective_status,
                "agg_status": aggregate_status,
            },
        )
    return "ACK/Jasmin"


async def _ingest_mo_message(
    remote_e164: str,
    pool_e164: str,
    content: str,
    *,
    expected_tenant: str | None = None,
    provider_event_id: str | None = None,
) -> dict | None:
    """Persist inbound SMS, STOP withdrawal and reply route exactly once."""
    try:
        sender=normalize_e164_pl(remote_e164)
        destination=normalize_e164_pl(pool_e164)
    except HTTPException:
        raise
    if provider_event_id is not None:
        if (
            not isinstance(provider_event_id,str)
            or not 1 <= len(provider_event_id) <= 128
            or any(ord(char)<32 for char in provider_event_id)
        ):
            raise HTTPException(422,"Invalid Android provider event id")
    try:
        prepared=prepare_inbound_sms(content)
    except InboundSmsValidationError as exc:
        raise HTTPException(422,str(exc)) from exc

    event_data: dict | None = None
    tenant: str | None = None
    async with SessionLocal() as db:
        async with db.begin():
            duplicate=None
            if provider_event_id is not None and expected_tenant is not None:
                duplicate=(await db.execute(text("""
                  SELECT id,thread_id,remote_e164,body,encoding,parts_count,agg_status
                  FROM sms_messages
                  WHERE tenant_id=CAST(:tenant AS uuid)
                    AND gateway_event_id=:event_id
                    AND direction='MO'
                  FOR UPDATE
                """),{
                    "tenant":expected_tenant,
                    "event_id":provider_event_id,
                })).mappings().first()

            if duplicate is not None:
                tenant=expected_tenant
                event_data={
                    "message_id":str(duplicate["id"]),
                    "thread_id":str(duplicate["thread_id"]),
                    "remote_e164":duplicate["remote_e164"],
                    "pool_number":destination,
                    "body":duplicate["body"],
                    "encoding":duplicate["encoding"],
                    "parts_count":int(duplicate["parts_count"]),
                    "direction":"MO",
                    "agg_status":duplicate["agg_status"],
                    "opted_out":prepared["opted_out"],
                    "duplicate":True,
                }
            else:
                query=await db.execute(text("""
                  SELECT number_pool.id,number_pool.tenant_id,number_pool.capabilities
                  FROM number_pool
                  JOIN tenants
                    ON tenants.id=number_pool.tenant_id
                   AND tenants.status='ACTIVE'
                  WHERE number_pool.e164_number=:did
                    AND number_pool.status='ACTIVE'
                    AND number_pool.verified_at IS NOT NULL
                    AND number_pool.capabilities->>'sms_mo'='true'
                    AND (
                        CAST(:expected_tenant AS uuid) IS NULL
                        OR number_pool.tenant_id=CAST(:expected_tenant AS uuid)
                    )
                  FOR UPDATE OF number_pool
                """),{"did":destination,"expected_tenant":expected_tenant})
                number=query.mappings().first()
                if not number:
                    return None

                tenant=str(number["tenant_id"])
                number_id=number["id"]
                thread_id=str(uuid.uuid5(uuid.NAMESPACE_URL,tenant+":"+sender))
                message_id=str(uuid.uuid4())
                opted_out=prepared["opted_out"]
                capabilities=number["capabilities"] or {}

                if capabilities.get("sms_mt") is True:
                    await db.execute(text("""
                      INSERT INTO sticky_sender_routes(
                        tenant_id,recipient_e164,number_id,last_activity,expires_at
                      )
                      VALUES(CAST(:tenant AS uuid),:recipient,:number,now(),NULL)
                      ON CONFLICT(tenant_id,recipient_e164)
                      DO UPDATE SET number_id=EXCLUDED.number_id,
                                    last_activity=now(),expires_at=NULL
                    """),{
                        "tenant":tenant,
                        "recipient":sender,
                        "number":number_id,
                    })

                await db.execute(text("""
                  INSERT INTO sms_messages(
                    id,tenant_id,thread_id,direction,number_id,remote_e164,
                    body,encoding,parts_count,agg_status,finalized_at,gateway_event_id
                  )
                  VALUES(
                    CAST(:id AS uuid),CAST(:tenant AS uuid),CAST(:thread AS uuid),
                    'MO',:number,:sender,:body,:encoding,:parts,'RECEIVED',now(),:event_id
                  )
                """),{
                    "id":message_id,
                    "tenant":tenant,
                    "thread":thread_id,
                    "number":number_id,
                    "sender":sender,
                    "body":prepared["text"],
                    "encoding":prepared["encoding"],
                    "parts":prepared["parts_count"],
                    "event_id":provider_event_id,
                })

                if opted_out:
                    await db.execute(text("""
                      INSERT INTO opt_outs(tenant_id,recipient_e164,source)
                      VALUES(CAST(:tenant AS uuid),:recipient,'SMS_STOP')
                      ON CONFLICT(tenant_id,recipient_e164) DO NOTHING
                    """),{"tenant":tenant,"recipient":sender})
                    await db.execute(text("""
                      UPDATE consent_registry
                      SET status='WITHDRAWN',
                          withdrawn_at=COALESCE(withdrawn_at,now()),
                          withdrawn_source=COALESCE(withdrawn_source,'SMS_STOP'),
                          withdrawal_evidence_reference=COALESCE(
                            withdrawal_evidence_reference,:message_id
                          )
                      WHERE tenant_id=CAST(:tenant AS uuid)
                        AND recipient_e164=:recipient
                        AND purpose='MARKETING'
                        AND status='ACTIVE'
                    """),{"tenant":tenant,"recipient":sender,"message_id":message_id})
                    await db.execute(text("""
                      INSERT INTO consent_events(
                        tenant_id,recipient_e164,purpose,event_type,source,evidence_reference
                      )
                      VALUES(
                        CAST(:tenant AS uuid),:recipient,'MARKETING','WITHDRAWN',
                        'SMS_STOP',:evidence
                      )
                      ON CONFLICT DO NOTHING
                    """),{
                        "tenant":tenant,
                        "recipient":sender,
                        "evidence":message_id,
                    })

                event_data={
                    "message_id":message_id,
                    "thread_id":thread_id,
                    "remote_e164":sender,
                    "pool_number":destination,
                    "body":prepared["text"],
                    "encoding":prepared["encoding"],
                    "parts_count":prepared["parts_count"],
                    "direction":"MO",
                    "agg_status":"RECEIVED",
                    "opted_out":opted_out,
                    "duplicate":False,
                }

    if event_data is not None and tenant is not None:
        await publish_ws_best_effort(tenant,{"type":"sms.received",**event_data})
    return event_data


@app.post("/internal/jasmin/mo")
async def jasmin_mo(request:Request,x_jasmin_signature:str|None=Header(default=None)):
    raw=await request.body()
    if not verify_callback_signature(raw,x_jasmin_signature):
        raise HTTPException(401,"Invalid callback signature")
    try:
        payload=JasminMo.model_validate_json(raw)
    except Exception as exc:
        raise HTTPException(422,"Invalid MO payload") from exc

    result=await _ingest_mo_message(payload.from_,payload.to,payload.content)
    if result is None:
        return {"ack":"unknown_did"}
    return {"ack":"accepted","message_id":result["message_id"]}


@app.api_route("/internal/jasmin/native-mo", methods=["GET","POST"], response_class=PlainTextResponse)
async def jasmin_native_mo(request:Request, token:str|None=None):
    """Accept token-authenticated native Jasmin form callbacks."""
    supplied_tokens=request.query_params.getlist("token")
    if len(supplied_tokens)!=1 or token!=supplied_tokens[0]:
        raise HTTPException(401,"Invalid native Jasmin MO token")
    if request.method=="POST":
        content_type=request.headers.get("content-type","").split(";",1)[0].strip().lower()
        if content_type!="application/x-www-form-urlencoded":
            raise HTTPException(415,"Expected form-urlencoded Jasmin MO callback")
        raw=await request.body()
    else:
        query_fields=[
            (key,value)
            for key,value in request.query_params.multi_items()
            if key!="token"
        ]
        raw=urlencode(query_fields).encode("utf-8")
    try:
        payload=parse_native_mo(
            raw,
            token,
            reveal_secret(settings.jasmin_mo_token),
        )
    except JasminMoError as exc:
        status_code=401 if "token" in str(exc).lower() else 422
        raise HTTPException(status_code,"Invalid native Jasmin MO callback") from exc

    try:
        result=await _ingest_mo_message(
            payload.from_e164,
            payload.to_e164,
            payload.content,
        )
    except HTTPException as exc:
        # Invalid numbers/content are permanent callback failures. The sender
        # can inspect the response; valid DIDs still commit before ACK.
        raise HTTPException(exc.status_code,"Invalid native Jasmin MO data") from exc

    if result is None:
        logger.warning("jasmin_native_mo_unknown_or_inactive_did")
    return PlainTextResponse("ACK/Jasmin",status_code=200)



async def _process_android_gateway_event(
    tenant_id: str,
    device_id: str,
    envelope: dict,
) -> None:
    provider_event_type = envelope["event"]
    event_type = {
        "message:sent": "sms:sent",
        "message:delivered": "sms:delivered",
        "message:failed": "sms:failed",
        "message:cancelled": "sms:cancelled",
    }.get(provider_event_type, provider_event_type)
    provider_device_id = envelope["deviceId"]
    payload = envelope["payload"]

    if event_type == "app:started":
        sim_cards = payload.get("simCards", payload.get("sim_cards", []))
        if not isinstance(sim_cards, list):
            raise AndroidWebhookError(
                "Android app-started event has invalid SIM inventory",
                http_status=422,
                error_code="ANDROID_SIM_INVENTORY_INVALID",
            )
        async with SessionLocal() as db:
            await gateway_device_registry.sync_sim_cards(
                db,
                tenant_id=tenant_id,
                device_id=device_id,
                provider_device_id=provider_device_id,
                sim_cards=sim_cards,
            )
        await publish_ws_best_effort(
            tenant_id,
            {
                "type": "gateway.device_status",
                "device_id": device_id,
                "status": "ONLINE",
                "sim_count": len(sim_cards),
            },
        )
        return

    if event_type == "system:ping":
        health_payload = payload.get("health")
        health_status = (
            health_payload.get("status","").strip().lower()
            if isinstance(health_payload,dict)
            and isinstance(health_payload.get("status"),str)
            else ""
        )
        if health_status not in {"pass","warn","fail","healthy","ok","ready","degraded","unhealthy","unavailable"}:
            raise AndroidWebhookError(
                "Android system ping has an invalid health status",
                http_status=422,
                error_code="ANDROID_PING_HEALTH_INVALID",
            )
        device_healthy = health_status in {"pass","healthy","ok","ready"}
        device_degraded = health_status in {"warn","degraded"}
        async with SessionLocal() as db:
            async with db.begin():
                result = await db.execute(
                    text("""
                      UPDATE gateway_devices
                      SET provider_device_id=COALESCE(provider_device_id,:provider_id),
                          status=CASE
                            WHEN registered_webhooks @> CAST(:required_webhooks AS jsonb)
                              AND CAST(:device_healthy AS boolean) THEN 'ONLINE'
                            WHEN CAST(:device_degraded AS boolean)
                              OR registered_webhooks @> CAST(:required_webhooks AS jsonb)
                                  IS FALSE THEN 'PENDING'
                            ELSE 'OFFLINE'
                          END,
                          last_seen_at=now(),
                          last_health_ok_at=CASE
                            WHEN CAST(:device_healthy AS boolean) THEN now()
                            ELSE last_health_ok_at
                          END,
                          last_error_code=CASE
                            WHEN CAST(:device_healthy AS boolean)
                              AND registered_webhooks @> CAST(:required_webhooks AS jsonb)
                              THEN NULL
                            WHEN CAST(:device_degraded AS boolean)
                              THEN 'ANDROID_DEVICE_DEGRADED'
                            WHEN registered_webhooks @> CAST(:required_webhooks AS jsonb)
                              IS FALSE THEN 'ANDROID_WEBHOOK_REGISTRATION_INCOMPLETE'
                            ELSE 'ANDROID_DEVICE_UNHEALTHY'
                          END,
                          updated_at=now()
                      WHERE id=CAST(:device AS uuid)
                        AND tenant_id=CAST(:tenant AS uuid)
                        AND (provider_device_id IS NULL OR provider_device_id=:provider_id)
                      RETURNING id
                    """),
                    {
                        "provider_id": provider_device_id,
                        "device_healthy":device_healthy,
                        "device_degraded":device_degraded,
                        "required_webhooks": json.dumps(list(ANDROID_WEBHOOK_EVENTS)),
                        "device": device_id,
                        "tenant": tenant_id,
                    },
                )
                if result.scalar_one_or_none() is None:
                    raise AndroidWebhookError(
                        "Android provider device identity does not match registered device",
                        http_status=403,
                        error_code="ANDROID_DEVICE_ID_MISMATCH",
                    )
        return

    if event_type == "sms:received":
        message_value = payload.get("message")
        if isinstance(message_value, dict):
            content = message_value.get("text", message_value.get("body"))
        elif isinstance(message_value, str):
            content = message_value
        else:
            content = payload.get("text")
        sender = payload.get("sender") or payload.get("phoneNumber")
        recipient = payload.get("recipient")

        if not isinstance(sender, str) or not isinstance(content, str) or not content:
            raise AndroidWebhookError(
                "Android inbound SMS is missing sender or text",
                http_status=422,
                error_code="ANDROID_MO_PAYLOAD_INVALID",
            )

        try:
            requested_sim_number = payload.get("simNumber")
            sim_number = int(requested_sim_number) if requested_sim_number is not None else None
        except (TypeError, ValueError) as exc:
            raise AndroidWebhookError(
                "Android inbound SMS has an invalid SIM number",
                http_status=422,
                error_code="ANDROID_MO_SIM_NUMBER_INVALID",
            ) from exc
        if sim_number is not None and not 1 <= sim_number <= 3:
            raise AndroidWebhookError(
                "Android inbound SMS SIM number is outside the supported range",
                http_status=422,
                error_code="ANDROID_MO_SIM_NUMBER_INVALID",
            )

        async with SessionLocal() as db:
            if sim_number is not None:
                sim = await gateway_device_registry.resolve_sim(
                    db,
                    device_id=device_id,
                    sim_number=sim_number,
                )
            else:
                # The Android API allows a null SIM number. Resolve only when
                # recipient MSISDN or a single eligible SIM makes the route unique.
                result = await db.execute(text("""
                  SELECT s.id AS gateway_sim_id,s.tenant_id,s.phone_number,
                         s.status AS sim_status,d.status AS device_status,
                         n.id AS number_id,n.e164_number,n.status AS number_status,
                         n.verified_at,n.capabilities,n.sms_transport
                  FROM gateway_sims s
                  JOIN gateway_devices d ON d.id=s.gateway_device_id
                  JOIN number_pool n ON n.gateway_sim_id=s.id
                  WHERE s.gateway_device_id=CAST(:device AS uuid)
                    AND s.tenant_id=CAST(:tenant AS uuid)
                    AND d.tenant_id=CAST(:tenant AS uuid)
                    AND n.tenant_id=CAST(:tenant AS uuid)
                    AND s.status='ACTIVE'
                    AND d.status='ONLINE'
                    AND n.status='ACTIVE'
                    AND n.verified_at IS NOT NULL
                    AND n.capabilities->>'sms_mo'='true'
                    AND (
                      :recipient IS NULL
                      OR COALESCE(s.phone_number,n.e164_number)=:recipient
                      OR n.e164_number=:recipient
                    )
                  ORDER BY s.sim_number
                  LIMIT 2
                """),{
                    "device":device_id,
                    "tenant":tenant_id,
                    "recipient":recipient.strip() if isinstance(recipient,str) and recipient.strip() else None,
                })
                matches=result.mappings().all()
                sim=matches[0] if len(matches)==1 else None
                if len(matches)>1:
                    raise AndroidWebhookError(
                        "Android MO did not identify a unique SIM slot",
                        http_status=409,
                        error_code="ANDROID_MO_SIM_AMBIGUOUS",
                    )
        if sim is None:
            raise AndroidWebhookError(
                "Android inbound SMS references an unknown or ambiguous SIM",
                http_status=503,
                error_code="ANDROID_MO_SIM_NOT_SYNCED",
            )
        if str(sim["tenant_id"]) != tenant_id:
            raise AndroidWebhookError(
                "Android SIM tenant does not match device tenant",
                http_status=403,
                error_code="ANDROID_MO_TENANT_MISMATCH",
            )
        if (
            sim["sim_status"] != "ACTIVE"
            or sim["device_status"] != "ONLINE"
            or sim["number_status"] != "ACTIVE"
            or sim["verified_at"] is None
            or sim["sms_transport"] != "ANDROID"
            or not (sim["capabilities"] or {}).get("sms_mo",False)
        ):
            raise AndroidWebhookError(
                "Android SIM and assigned number are not active, verified and MO-capable",
                http_status=503,
                error_code="ANDROID_MO_NUMBER_NOT_READY",
            )
        sim_number_e164 = sim["phone_number"] or sim["e164_number"]
        if not isinstance(sim_number_e164, str):
            raise AndroidWebhookError(
                "Android SIM has no configured E.164 number",
                http_status=503,
                error_code="ANDROID_MO_SIM_NUMBER_UNCONFIGURED",
            )
        destination = recipient.strip() if isinstance(recipient, str) and recipient.strip() else sim_number_e164
        try:
            destination = normalize_e164_pl(destination)
            sim_number_e164 = normalize_e164_pl(sim_number_e164)
            sender = normalize_e164_pl(sender)
        except HTTPException as exc:
            raise AndroidWebhookError(
                "Android MO contains invalid Polish phone numbers",
                http_status=422,
                error_code="ANDROID_MO_NUMBER_INVALID",
            ) from exc
        if destination != sim_number_e164:
            raise AndroidWebhookError(
                "Android MO destination does not match the SIM inventory",
                http_status=403,
                error_code="ANDROID_MO_DESTINATION_MISMATCH",
            )

        accepted = await _ingest_mo_message(
            sender,
            destination,
            content,
            expected_tenant=tenant_id,
            provider_event_id=str(envelope["id"]),
        )
        if accepted is None:
            raise AndroidWebhookError(
                "Android MO number is not active, verified and SMS-MO capable",
                http_status=503,
                error_code="ANDROID_MO_NUMBER_NOT_READY",
            )
        return

    if event_type in {"sms:sent", "sms:delivered", "sms:failed", "sms:cancelled"}:
        message_id = payload.get("messageId")
        if not isinstance(message_id, str):
            raise AndroidWebhookError(
                "Android SMS event has no message identifier",
                http_status=422,
                error_code="ANDROID_SMS_MESSAGE_ID_MISSING",
            )
        if len(message_id) != 36:
            raise AndroidWebhookError(
                "Android SMS message identifier is not a canonical gateway UUID",
                http_status=422,
                error_code="ANDROID_SMS_MESSAGE_ID_INVALID",
            )
        try:
            normalized_message_id = str(uuid.UUID(message_id))
        except (ValueError, TypeError) as exc:
            raise AndroidWebhookError(
                "Android SMS event message identifier is invalid",
                http_status=422,
                error_code="ANDROID_SMS_MESSAGE_ID_INVALID",
            ) from exc
        if normalized_message_id != message_id:
            raise AndroidWebhookError(
                "Android SMS event message identifier is not canonical",
                http_status=422,
                error_code="ANDROID_SMS_MESSAGE_ID_INVALID",
            )

        provider_event_id = str(envelope["id"])
        should_emit_event = True
        async with SessionLocal() as db:
            async with db.begin():
                row = (await db.execute(
                    text("""
                      SELECT m.id,m.tenant_id,m.number_id,m.parts_count,m.agg_status,
                             m.gateway_event_id,m.gateway_failed_event_id,
                             m.gateway_cancelled_event_id,
                             n.gateway_sim_id,n.e164_number,n.carrier_id,
                             s.gateway_device_id,s.sms_cost_micropln
                      FROM sms_messages m
                      JOIN number_pool n ON n.id=m.number_id
                      JOIN gateway_sims s ON s.id=n.gateway_sim_id
                      WHERE m.id=CAST(:message AS uuid)
                        AND m.tenant_id=CAST(:tenant AS uuid)
                        AND m.direction='MT'
                        AND n.sms_transport='ANDROID'
                        AND s.gateway_device_id=CAST(:device AS uuid)
                      FOR UPDATE OF m
                    """),
                    {
                        "message": normalized_message_id,
                        "tenant": tenant_id,
                        "device": device_id,
                    },
                )).mappings().first()
                if row is None:
                    raise AndroidWebhookError(
                        "Android SMS message correlation is not ready",
                        http_status=503,
                        error_code="ANDROID_SMS_CORRELATION_NOT_READY",
                    )

                if event_type == "sms:sent":
                    # A terminal failure/cancellation may arrive before this webhook
                    # because provider retries can reorder deliveries. Never regress it.
                    should_emit_event = (
                        row["gateway_event_id"] is None
                        and row["gateway_failed_event_id"] is None
                        and row["gateway_cancelled_event_id"] is None
                    )
                    if should_emit_event:
                        reported_parts = payload.get("partsCount", int(row["parts_count"]))
                        try:
                            reported_parts = int(reported_parts)
                        except (TypeError, ValueError) as exc:
                            raise AndroidWebhookError(
                                "Android sent event has an invalid partsCount",
                                http_status=422,
                                error_code="ANDROID_PARTS_COUNT_INVALID",
                            ) from exc
                        if reported_parts == -1:
                            reported_parts = int(row["parts_count"])
                        if reported_parts != int(row["parts_count"]) or not 1 <= reported_parts <= 10:
                            raise AndroidWebhookError(
                                "Android partsCount does not match the queued SMS segmentation",
                                http_status=409,
                                error_code="ANDROID_PARTS_COUNT_MISMATCH",
                            )
                        await db.execute(
                            text("""
                              UPDATE sms_messages
                              SET gateway_event_id=:event_id
                              WHERE id=CAST(:message AS uuid)
                                AND gateway_event_id IS NULL
                            """),
                            {
                                "event_id": provider_event_id,
                                "message": normalized_message_id,
                            },
                        )
                        for part_seq in range(1, reported_parts + 1):
                            await db.execute(
                                text("""
                                  INSERT INTO sms_parts_dlr(
                                    message_id,part_seq,carrier_id,dlr_state
                                  )
                                  VALUES(
                                    CAST(:message AS uuid),:part,:carrier,'ENROUTE'
                                  )
                                  ON CONFLICT(message_id,part_seq) DO NOTHING
                                """),
                                {
                                    "message": normalized_message_id,
                                    "part": part_seq,
                                    "carrier": row["carrier_id"],
                                },
                            )

                elif event_type == "sms:delivered":
                    # The provider sends one receipt for each individual part.
                    # Store the webhook id on that part, not on the logical message.
                    already_applied = bool((await db.execute(
                        text("""
                          SELECT 1
                          FROM sms_parts_dlr
                          WHERE message_id=CAST(:message AS uuid)
                            AND gateway_event_id=:event_id
                          LIMIT 1
                        """),
                        {
                            "message": normalized_message_id,
                            "event_id": provider_event_id,
                        },
                    )).scalar_one_or_none())
                    should_emit_event = (
                        not already_applied
                        and row["gateway_cancelled_event_id"] is None
                    )
                    if should_emit_event:
                        pending_part = (await db.execute(
                            text("""
                              SELECT id
                              FROM sms_parts_dlr
                              WHERE message_id=CAST(:message AS uuid)
                                AND dlr_state IN ('QUEUED','SENT','ENROUTE')
                              ORDER BY part_seq
                              LIMIT 1
                              FOR UPDATE
                            """),
                            {"message": normalized_message_id},
                        )).scalar_one_or_none()
                        if pending_part is None:
                            part_count = int((await db.execute(
                                text("""
                                  SELECT COUNT(*)
                                  FROM sms_parts_dlr
                                  WHERE message_id=CAST(:message AS uuid)
                                """),
                                {"message": normalized_message_id},
                            )).scalar_one())
                            if part_count == 0:
                                if row["gateway_failed_event_id"] is not None:
                                    should_emit_event = False
                                else:
                                    raise AndroidWebhookError(
                                        "Android delivery report arrived before sent correlation",
                                        http_status=503,
                                        error_code="ANDROID_DLR_PARTS_NOT_READY",
                                    )
                            else:
                                should_emit_event = False
                        else:
                            await db.execute(
                                text("""
                                  UPDATE sms_parts_dlr
                                  SET dlr_state='DELIVRD',
                                      gateway_event_id=:event_id,
                                      done_at=COALESCE(done_at,now())
                                  WHERE id=:part_id
                                """),
                                {
                                    "part_id": pending_part,
                                    "event_id": provider_event_id,
                                },
                            )

                elif event_type == "sms:failed":
                    # The provider sends one logical failure event when any part
                    # fails; the other parts may still be delivered later. Mark
                    # exactly one pending segment and preserve the rest as ENROUTE.
                    should_emit_event = (
                        row["gateway_failed_event_id"] is None
                        and row["gateway_cancelled_event_id"] is None
                    )
                    if should_emit_event:
                        part_states_now = (await db.execute(
                            text("""
                              SELECT id
                              FROM sms_parts_dlr
                              WHERE message_id=CAST(:message AS uuid)
                                AND dlr_state IN ('QUEUED','SENT','ENROUTE')
                              ORDER BY part_seq
                              LIMIT 1
                              FOR UPDATE
                            """),
                            {"message": normalized_message_id},
                        )).scalar_one_or_none()
                        part_count_now = int((await db.execute(
                            text("""
                              SELECT COUNT(*) FROM sms_parts_dlr
                              WHERE message_id=CAST(:message AS uuid)
                            """),
                            {"message": normalized_message_id},
                        )).scalar_one())
                        if part_count_now > 0 and part_states_now is None:
                            # All parts are already terminal; a delayed failure
                            # callback cannot overwrite their recorded outcomes.
                            should_emit_event = False
                        else:
                            await db.execute(
                                text("""
                                  UPDATE sms_messages
                                  SET gateway_failed_event_id=:event_id
                                  WHERE id=CAST(:message AS uuid)
                                    AND gateway_failed_event_id IS NULL
                                """),
                                {
                                    "event_id": provider_event_id,
                                    "message": normalized_message_id,
                                },
                            )
                            if part_states_now is not None:
                                reason_text = normalize_android_failure_reason(
                                    payload.get("reason")
                                )
                                await db.execute(
                                    text("""
                                      UPDATE sms_parts_dlr
                                      SET dlr_state='UNDELIV',
                                          network_err=:reason,
                                          done_at=COALESCE(done_at,now())
                                      WHERE id=:part_id
                                    """),
                                    {
                                        "reason": reason_text,
                                        "part_id": part_states_now,
                                    },
                                )

                else:  # sms:cancelled is sent only before any segment was transmitted.
                    should_emit_event = (
                        row["gateway_cancelled_event_id"] is None
                        and row["gateway_failed_event_id"] is None
                    )
                    if should_emit_event:
                        if row["gateway_event_id"] is not None:
                            # A cancelled notification after sms:sent contradicts the
                            # provider contract; do not overwrite a real send.
                            should_emit_event = False
                        else:
                            await db.execute(
                                text("""
                                  UPDATE sms_messages
                                  SET gateway_cancelled_event_id=:event_id,
                                      agg_status='FAILED',
                                      finalized_at=COALESCE(finalized_at,now())
                                  WHERE id=CAST(:message AS uuid)
                                    AND gateway_cancelled_event_id IS NULL
                                """),
                                {
                                    "event_id": provider_event_id,
                                    "message": normalized_message_id,
                                },
                            )

                part_states = (await db.execute(
                    text("""
                      SELECT dlr_state
                      FROM sms_parts_dlr
                      WHERE message_id=CAST(:message AS uuid)
                      ORDER BY part_seq
                    """),
                    {"message": normalized_message_id},
                )).scalars().all()
                if part_states:
                    aggregate = aggregate_dlr_states(part_states)
                else:
                    aggregate = "FAILED" if event_type == "sms:cancelled" else (
                        "FAILED" if event_type == "sms:failed" else row["agg_status"]
                    )

                await db.execute(
                    text("""
                      UPDATE sms_messages
                      SET agg_status=CASE
                            WHEN gateway_cancelled_event_id IS NOT NULL THEN 'FAILED'
                            ELSE :status
                          END,
                          provider_message_id=COALESCE(provider_message_id,:provider_id),
                          finalized_at=CASE
                            WHEN :status IN ('DELIVRD','PARTIAL','UNDELIV','EXPIRED','FAILED')
                              OR gateway_cancelled_event_id IS NOT NULL
                            THEN COALESCE(finalized_at,now())
                            ELSE finalized_at
                          END
                      WHERE id=CAST(:message AS uuid)
                    """),
                    {
                        "status": aggregate,
                        "provider_id": normalized_message_id,
                        "message": normalized_message_id,
                    },
                )
                final_row = (await db.execute(
                    text("""
                      SELECT agg_status
                      FROM sms_messages
                      WHERE id=CAST(:message AS uuid)
                    """),
                    {"message": normalized_message_id},
                )).mappings().one()
                event_data = {
                    "message_id": normalized_message_id,
                    "agg_status": final_row["agg_status"],
                    "provider_message_id": normalized_message_id,
                    "transport": "ANDROID",
                    "provider_event": event_type,
                    "parts_count": len(part_states),
                    "delivered_parts": sum(1 for state in part_states if state == "DELIVRD"),
                }
                if should_emit_event:
                    await enqueue_sms_webhook(
                        db,
                        normalized_message_id,
                        event_type.replace(":", "."),
                        event_data,
                    )
                    if event_type == "sms:sent":
                        await gateway_cost_ledger.record_android_sms(
                            db,
                            tenant_id=tenant_id,
                            device_id=device_id,
                            sim_id=str(row["gateway_sim_id"]),
                            number_id=str(row["number_id"]),
                            message_id=normalized_message_id,
                            segment_count=int(row["parts_count"]),
                            sms_cost_micropln=int(row["sms_cost_micropln"]),
                        )

        if should_emit_event:
            await publish_ws_best_effort(
                tenant_id,
                {"type": "sms.status", **event_data},
            )
        return

    raise AndroidWebhookError(
        "Unsupported Android gateway event",
        http_status=422,
        error_code="ANDROID_WEBHOOK_EVENT",
    )


@app.post("/v1/dev/simulate-mo")
async def simulate_mo(
    payload:MockMoSimulateRequest,
    tenant:str=Depends(require_api_key),
):
    if settings.jasmin_mode!="simulator":
        raise HTTPException(403,"MO simulation is available only in Jasmin simulator mode")
    result=await _ingest_mo_message(
        payload.from_e164,
        payload.to_pool_e164,
        payload.content,
        expected_tenant=tenant,
    )
    if result is None:
        raise HTTPException(404,"No verified active SMS-MO number matches the supplied DID")
    return result



@app.post("/v1/voice/webrtc-token",response_model=WebRtcTokenResponse)
async def webrtc_token(
    payload:WebRtcTokenRequest|None=None,
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    agent_id=payload.agent_id if payload is not None else "agent1001"
    if agent_id not in settings.sip_allowed_agent_extensions_list:
        raise HTTPException(403,"SIP agent is not authorized for this gateway")
    try:
        turn_username,turn_credential=generate_turn_credentials(
            agent_id,
            ttl_seconds=settings.turn_ttl_seconds,
        )
        sip_password=generate_ephemeral_sip_password(
            agent_id,
            ttl_seconds=settings.turn_ttl_seconds,
        )
        ha1,ha1b=generate_sip_digest_ha1(
            agent_id,
            settings.sip_domain,
            sip_password,
        )
    except SecurityError as exc:
        raise HTTPException(422,str(exc)) from exc

    # Kamailio auth_db reads only the non-expired HA1/HA1b view.
    # No plaintext SIP password is stored in PostgreSQL.
    sip_expiry=int(sip_password.split(".",1)[0])
    sip_expires_at=datetime.fromtimestamp(sip_expiry,tz=timezone.utc)
    await db.execute(text("""
      INSERT INTO sip_agent_credentials(
        username,domain,tenant_id,ha1,ha1b,expires_at,updated_at
      )
      VALUES(
        :username,:domain,CAST(:tenant AS uuid),:ha1,:ha1b,:expires_at,now()
      )
      ON CONFLICT(username,domain)
      DO UPDATE SET
        tenant_id=EXCLUDED.tenant_id,
        ha1=EXCLUDED.ha1,
        ha1b=EXCLUDED.ha1b,
        expires_at=EXCLUDED.expires_at,
        updated_at=now()
    """),{
        "username":agent_id,
        "domain":settings.sip_domain,
        "tenant":tenant,
        "ha1":ha1,
        "ha1b":ha1b,
        "expires_at":sip_expires_at,
    })

    clips=(await db.execute(text("""
      SELECT id,e164_number
      FROM number_pool
      WHERE tenant_id=CAST(:tenant AS uuid)
        AND status='ACTIVE'
        AND verified_at IS NOT NULL
        AND capabilities @> CAST('{"voice_out":true}' AS jsonb)
      ORDER BY created_at ASC,id ASC
    """),{"tenant":tenant})).mappings().all()

    import jwt
    now=datetime.now(timezone.utc)
    session_token=jwt.encode(
        {
            "tenant":tenant,
            "sub":agent_id,
            "exp":sip_expiry,
        },
        reveal_secret(settings.sip_jwt_secret),
        algorithm="HS256",
    )
    turn_urls=settings.turn_urls_list
    turn_payload={
        "urls":turn_urls,
        "username":turn_username,
        "credential":turn_credential,
    }

    await db.commit()
    return WebRtcTokenResponse(
        wss_url=settings.sip_wss_url,
        sip_uri=f"sip:{agent_id}@{settings.sip_domain}",
        authorization_username=agent_id,
        ephemeral_password=sip_password,
        turn_urls=turn_urls,
        turn_username=turn_username,
        turn_credential=turn_credential,
        ttl_seconds=settings.turn_ttl_seconds,
        allowed_clips=[
            {"id":str(row["id"]),"e164_number":row["e164_number"]}
            for row in clips
        ],
        token=session_token,
        expires_at=sip_expires_at,
        sip_wss_url=settings.sip_wss_url,
        mode=settings.freeswitch_mode,
        turn=turn_payload,
    )

@app.get("/v1/voice/cdrs")
async def list_voice_cdrs(tenant:str=Depends(require_api_key),db:AsyncSession=Depends(get_db)):
    result=await db.execute(text("""
      SELECT call_uuid,direction,origination_status,caller_e164,callee_e164,
             sip_hangup_code,billsec,recording_uri,consent_basis,started_at,ended_at
      FROM voice_cdrs
      WHERE tenant_id=CAST(:tenant AS uuid)
      ORDER BY started_at DESC,call_uuid DESC
      LIMIT 100
    """),{"tenant":tenant})
    return [dict(row) for row in result.mappings().all()]


@app.post("/internal/voice/inbound-route")
async def resolve_inbound_call_route(
    request:Request,
    x_internal_signature:str|None=Header(default=None,alias="X-Internal-Signature"),
    db:AsyncSession=Depends(get_db),
):
    raw=await request.body()
    if not raw or len(raw)>4096:
        raise HTTPException(422,"Invalid inbound route request size")
    if not verify_callback_signature(raw,x_internal_signature):
        raise HTTPException(401,"Invalid internal callback signature")
    try:
        payload=InboundRouteRequest.model_validate_json(raw)
    except Exception as exc:
        raise HTTPException(422,"Invalid inbound route request") from exc

    result=await db.execute(text("""
      SELECT np.id,np.tenant_id,np.e164_number,ssr.assigned_agent
      FROM number_pool np
      JOIN tenants t ON t.id=np.tenant_id AND t.status='ACTIVE'
      LEFT JOIN sticky_sender_routes ssr
        ON ssr.tenant_id=np.tenant_id
       AND ssr.number_id=np.id
       AND ssr.recipient_e164=:caller
      WHERE np.e164_number=:did
        AND np.status='ACTIVE'
        AND np.verified_at IS NOT NULL
        AND np.capabilities @> CAST('{"voice_in":true}' AS jsonb)
      LIMIT 1
    """),{"caller":payload.caller,"did":payload.did})
    row=result.mappings().first()
    if not row:
        raise HTTPException(404,"No verified inbound voice DID matches this route")
    if row["assigned_agent"] is None:
        raise HTTPException(409,"The inbound DID has no assigned agent; no fallback agent is configured")

    tenant=str(row["tenant_id"])
    agent_id=str(row["assigned_agent"])
    event={
        "caller_e164":payload.caller,
        "did_e164":payload.did,
        "number_id":str(row["id"]),
        "assigned_agent_id":agent_id,
    }
    await db.commit()
    await publish_ws_best_effort(tenant,{"type":"call.incoming",**event})
    return {
        "target_agent_id":agent_id,
        "tenant_id":tenant,
        "number_id":str(row["id"]),
    }


@app.post("/v1/voice/calls")
async def voice_call(
    payload:VoiceCallRequest,
    tenant:str=Depends(require_api_key),
    db:AsyncSession=Depends(get_db),
):
    number=await verify_clip_ownership(db,tenant,payload.from_number_id)
    if payload.record:
        raise HTTPException(
            409,
            "Call recording is disabled until consent, participant notice, access control and retention are implemented",
        )
    if payload.agent_ext not in settings.sip_allowed_agent_extensions_list:
        raise HTTPException(403,"SIP agent extension is not authorized for this gateway")
    if not number.get("sip_trunk_id"):
        raise HTTPException(503,"Verified voice number has no configured SIP trunk")

    await db.commit()
    call_uuid=uuid.uuid4()
    async with db.begin():
        await db.execute(text("""
          INSERT INTO voice_cdrs(
            call_uuid,tenant_id,number_id,direction,origination_status,
            caller_e164,callee_e164,consent_basis
          )
          VALUES(
            :id,CAST(:tenant AS uuid),:number,'OUTBOUND','ORIGINATING',
            :caller,:callee,:basis
          )
        """),{
            "id":str(call_uuid),
            "tenant":tenant,
            "number":number["id"],
            "caller":number["e164_number"],
            "callee":payload.to,
            "basis":payload.consent_basis,
        })

    try:
        call=await freeswitch.originate_click_to_call(
            number["e164_number"],
            payload.to,
            payload.agent_ext,
            number["sip_trunk_id"],
            record=payload.record,
            call_uuid=call_uuid,
        )
    except FreeSwitchError as exc:
        # A provider rejection is definitive; a transport timeout after command
        # submission is not. Keep uncertain calls open for reconciliation.
        definite_failure=(
            "rejected call originate" in str(exc).lower()
            or "authentication failed" in str(exc).lower()
            or "password missing" in str(exc).lower()
            or "control characters" in str(exc).lower()
        )
        async with db.begin():
            await db.execute(text("""
              UPDATE voice_cdrs
              SET origination_status=:status,
                  ended_at=CASE WHEN :failed THEN now() ELSE NULL END
              WHERE call_uuid=:id
                AND origination_status='ORIGINATING'
            """),{
                "id":str(call_uuid),
                "status":"FAILED" if definite_failure else "UNKNOWN",
                "failed":definite_failure,
            })
        raise HTTPException(503,str(exc)) from exc
    except Exception as exc:
        async with db.begin():
            await db.execute(text("""
              UPDATE voice_cdrs
              SET origination_status='UNKNOWN'
              WHERE call_uuid=:id
                AND origination_status='ORIGINATING'
            """),{"id":str(call_uuid)})
        logger.error(
            "voice_origination_unexpected call_uuid=%s error_type=%s",
            str(call_uuid),
            type(exc).__name__,
        )
        raise HTTPException(503,"Voice origination outcome is uncertain; inspect CDR before retry") from exc

    returned_uuid=None
    for prefix in ("SIM-CALL-","FS-CALL-"):
        if call.startswith(prefix):
            try:
                returned_uuid=uuid.UUID(call[len(prefix):])
            except ValueError:
                returned_uuid=None
            break
    if returned_uuid != call_uuid:
        async with db.begin():
            await db.execute(text("""
              UPDATE voice_cdrs
              SET origination_status='UNKNOWN'
              WHERE call_uuid=:id
                AND origination_status='ORIGINATING'
            """),{"id":str(call_uuid)})
        raise HTTPException(502,"FreeSWITCH returned an unexpected call identifier; inspect CDR before retry")

    async with db.begin():
        await db.execute(text("""
          UPDATE voice_cdrs
          SET origination_status='ACCEPTED'
          WHERE call_uuid=:id
            AND origination_status='ORIGINATING'
        """),{"id":str(call_uuid)})

    event_data={
        "call_uuid":str(call_uuid),
        "provider_reference":call,
        "status":"ACCEPTED",
        "direction":"OUTBOUND",
        "caller_e164":number["e164_number"],
        "callee_e164":payload.to,
        "from":number["e164_number"],
        "to":payload.to,
    }
    await publish_ws_best_effort(tenant,{"type":"call.started",**event_data})
    return event_data

@app.websocket("/v1/ws")
async def websocket_endpoint(websocket:WebSocket,token:str):
    if not verify_api_key(token):
        await websocket.close(code=1008)
        return
    tenant=settings.default_tenant_id
    await ws_manager.connect(tenant,websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        await ws_manager.disconnect(tenant,websocket)
