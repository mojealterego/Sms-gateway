CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE TABLE IF NOT EXISTS tenants(
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(),name VARCHAR(160) NOT NULL,
 status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE' CHECK(status IN('ACTIVE','SUSPENDED')),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS number_pool(
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(),tenant_id UUID NOT NULL REFERENCES tenants(id),
 e164_number VARCHAR(16) NOT NULL UNIQUE CHECK(e164_number ~ '^\+48[1-9][0-9]{8}$'),
 carrier_id VARCHAR(32) NOT NULL,smpp_cid VARCHAR(64),sip_trunk_id VARCHAR(64),
 capabilities JSONB NOT NULL DEFAULT '{"sms_mt":false,"sms_mo":false,"voice_out":false,"voice_in":false}'::jsonb,
 status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE' CHECK(status IN('ACTIVE','QUARANTINE','DISABLED')),
 verified_at TIMESTAMPTZ,verification_reference VARCHAR(128),
 dlr_health_pct NUMERIC(5,2) NOT NULL DEFAULT 100 CHECK(dlr_health_pct BETWEEN 0 AND 100),
 daily_sms_cap INT NOT NULL DEFAULT 2000 CHECK(daily_sms_cap>0),last_assigned_at TIMESTAMPTZ,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS ix_number_pool_tenant_status ON number_pool(tenant_id,status);
CREATE TABLE IF NOT EXISTS sticky_sender_routes(
 tenant_id UUID NOT NULL REFERENCES tenants(id),recipient_e164 VARCHAR(16) NOT NULL CHECK(recipient_e164 ~ '^\+48[1-9][0-9]{8}$'),
 number_id UUID NOT NULL REFERENCES number_pool(id),assigned_agent UUID,last_activity TIMESTAMPTZ NOT NULL DEFAULT now(),
 expires_at TIMESTAMPTZ,PRIMARY KEY(tenant_id,recipient_e164));
CREATE TABLE IF NOT EXISTS sms_messages(
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(),tenant_id UUID NOT NULL REFERENCES tenants(id),thread_id UUID NOT NULL,
 direction VARCHAR(2) NOT NULL CHECK(direction IN('MT','MO')),number_id UUID NOT NULL REFERENCES number_pool(id),
 remote_e164 VARCHAR(16) NOT NULL,body TEXT NOT NULL,encoding VARCHAR(8) NOT NULL CHECK(encoding IN('GSM7','UCS2')),
 parts_count SMALLINT NOT NULL DEFAULT 1 CHECK(parts_count BETWEEN 1 AND 10),
 agg_status VARCHAR(20) NOT NULL DEFAULT 'QUEUED' CHECK(agg_status IN('QUEUED','SENT','ENROUTE','DELIVRD','PARTIAL','UNDELIV','EXPIRED','UNKNOWN','FAILED','RECEIVED')),
 provider_message_id VARCHAR(128),created_at TIMESTAMPTZ NOT NULL DEFAULT now(),finalized_at TIMESTAMPTZ);
CREATE INDEX IF NOT EXISTS ix_sms_thread ON sms_messages(tenant_id,thread_id,created_at DESC);
CREATE INDEX IF NOT EXISTS ix_sms_age ON sms_messages(agg_status,created_at);
CREATE TABLE IF NOT EXISTS sms_parts_dlr(
 id BIGSERIAL PRIMARY KEY,message_id UUID NOT NULL REFERENCES sms_messages(id) ON DELETE CASCADE,
 part_seq SMALLINT NOT NULL,carrier_id VARCHAR(32) NOT NULL,smsc_msg_id VARCHAR(128) NOT NULL,
 dlr_state VARCHAR(20) NOT NULL DEFAULT 'ENROUTE',network_err VARCHAR(32),raw_dlr_payload JSONB,
 submitted_at TIMESTAMPTZ NOT NULL DEFAULT now(),done_at TIMESTAMPTZ,UNIQUE(carrier_id,smsc_msg_id));
CREATE INDEX IF NOT EXISTS ix_dlr_message ON sms_parts_dlr(message_id,part_seq);
CREATE TABLE IF NOT EXISTS voice_cdrs(
 call_uuid UUID PRIMARY KEY,tenant_id UUID NOT NULL REFERENCES tenants(id),number_id UUID NOT NULL REFERENCES number_pool(id),
 direction VARCHAR(8) NOT NULL CHECK(direction IN('OUTBOUND','INBOUND')),caller_e164 VARCHAR(16) NOT NULL,
 callee_e164 VARCHAR(16) NOT NULL,sip_hangup_code SMALLINT,billsec INT NOT NULL DEFAULT 0,
 recording_uri TEXT,consent_basis VARCHAR(32),started_at TIMESTAMPTZ NOT NULL DEFAULT now(),ended_at TIMESTAMPTZ);
CREATE INDEX IF NOT EXISTS ix_cdr_started ON voice_cdrs(tenant_id,started_at DESC);
CREATE TABLE IF NOT EXISTS consent_registry(
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(),tenant_id UUID NOT NULL REFERENCES tenants(id),
 recipient_e164 VARCHAR(16) NOT NULL,purpose VARCHAR(24) NOT NULL CHECK(purpose IN('MARKETING','SERVICE','VOICE_RECORDING')),
 status VARCHAR(16) NOT NULL CHECK(status IN('ACTIVE','WITHDRAWN')),legal_basis VARCHAR(40) NOT NULL,
 source VARCHAR(80) NOT NULL,evidence_reference VARCHAR(256),granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 withdrawn_at TIMESTAMPTZ,UNIQUE(tenant_id,recipient_e164,purpose));
CREATE TABLE IF NOT EXISTS opt_outs(
 tenant_id UUID NOT NULL REFERENCES tenants(id),recipient_e164 VARCHAR(16) NOT NULL,
 source VARCHAR(24) NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(tenant_id,recipient_e164));
CREATE TABLE IF NOT EXISTS api_idempotency(
 tenant_id UUID NOT NULL REFERENCES tenants(id),idempotency_key VARCHAR(128) NOT NULL,
 request_hash CHAR(64) NOT NULL,response_json JSONB,status VARCHAR(16) NOT NULL DEFAULT 'IN_PROGRESS'
 CHECK(status IN('IN_PROGRESS','COMPLETED','FAILED')),created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(tenant_id,idempotency_key));
CREATE TABLE IF NOT EXISTS webhook_outbox(
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(),tenant_id UUID NOT NULL REFERENCES tenants(id),event_type VARCHAR(64) NOT NULL,
 destination_url TEXT NOT NULL,payload JSONB NOT NULL,attempts SMALLINT NOT NULL DEFAULT 0,
 next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),delivered_at TIMESTAMPTZ,last_error TEXT,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS ix_webhook_pending ON webhook_outbox(next_attempt_at) WHERE delivered_at IS NULL;
INSERT INTO tenants(id,name) VALUES('00000000-0000-4000-8000-000000000001','Local development tenant') ON CONFLICT(id) DO NOTHING;
