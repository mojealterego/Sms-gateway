-- PL Telco Gateway schema.
-- This script is executed by the official PostgreSQL image only on an empty
-- data directory. CREATE/ALTER statements are idempotent for safe re-runs.
-- Existing installations need a reviewed migration; init scripts are not
-- automatically replayed against an already initialized named volume.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS tenants (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(160) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE'
        CHECK (status IN ('ACTIVE', 'SUSPENDED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 1. Verified Polish DID inventory. A number is not usable until verified_at
-- is populated by an operator-provisioning workflow.
CREATE TABLE IF NOT EXISTS number_pool (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    e164_number VARCHAR(16) NOT NULL UNIQUE
        CHECK (e164_number ~ '^\+48[1-9][0-9]{8}$'),
    carrier_id VARCHAR(32) NOT NULL,
    smpp_cid VARCHAR(64),
    sip_trunk_id VARCHAR(64),
    capabilities JSONB NOT NULL DEFAULT
        '{"sms_mt":false,"sms_mo":false,"voice_out":false,"voice_in":false}'::jsonb
        CHECK (jsonb_typeof(capabilities) = 'object'),
    status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE'
        CHECK (status IN ('ACTIVE', 'QUARANTINE', 'DISABLED')),
    verified_at TIMESTAMPTZ,
    verification_reference VARCHAR(128),
    dlr_health_pct NUMERIC(5,2) NOT NULL DEFAULT 100.00
        CHECK (dlr_health_pct BETWEEN 0 AND 100),
    daily_sms_cap INT NOT NULL DEFAULT 2000 CHECK (daily_sms_cap > 0),
    daily_sms_sent INT NOT NULL DEFAULT 0 CHECK (daily_sms_sent >= 0),
    last_reset_date DATE NOT NULL DEFAULT CURRENT_DATE,
    last_assigned_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_number_pool_tenant_status
    ON number_pool (tenant_id, status);
CREATE INDEX IF NOT EXISTS ix_number_pool_eligible
    ON number_pool (tenant_id, last_assigned_at NULLS FIRST, created_at)
    WHERE status = 'ACTIVE' AND verified_at IS NOT NULL;

-- 2. Sticky sender mapping. Composite primary key guarantees one active
-- route per tenant/recipient; number_pool ownership is checked by application.
CREATE TABLE IF NOT EXISTS sticky_sender_routes (
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    recipient_e164 VARCHAR(16) NOT NULL
        CHECK (recipient_e164 ~ '^\+48[1-9][0-9]{8}$'),
    number_id UUID NOT NULL REFERENCES number_pool(id),
    assigned_agent UUID,
    last_activity TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ,
    PRIMARY KEY (tenant_id, recipient_e164)
);

CREATE INDEX IF NOT EXISTS ix_sticky_number_id
    ON sticky_sender_routes (number_id, recipient_e164);
CREATE INDEX IF NOT EXISTS ix_sticky_expiry
    ON sticky_sender_routes (expires_at)
    WHERE expires_at IS NOT NULL;

-- 3. Consent and opt-out records. Consent is purpose-scoped and withdrawal
-- is retained as evidence instead of deleting the original record.
CREATE TABLE IF NOT EXISTS consent_registry (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    recipient_e164 VARCHAR(16) NOT NULL
        CHECK (recipient_e164 ~ '^\+48[1-9][0-9]{8}$'),
    purpose VARCHAR(24) NOT NULL
        CHECK (purpose IN ('MARKETING', 'SERVICE', 'VOICE_RECORDING')),
    status VARCHAR(16) NOT NULL
        CHECK (status IN ('ACTIVE', 'WITHDRAWN')),
    legal_basis VARCHAR(40) NOT NULL,
    source VARCHAR(80) NOT NULL,
    evidence_reference VARCHAR(256),
    granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    withdrawn_at TIMESTAMPTZ,
    withdrawn_source VARCHAR(80),
    withdrawal_evidence_reference VARCHAR(256),
    UNIQUE (tenant_id, recipient_e164, purpose),
    CHECK (
        (status = 'ACTIVE' AND withdrawn_at IS NULL)
        OR (status = 'WITHDRAWN' AND withdrawn_at IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS ix_consent_active_lookup
    ON consent_registry (tenant_id, recipient_e164, purpose)
    WHERE status = 'ACTIVE';

-- Append-only history of every consent grant and withdrawal.
CREATE TABLE IF NOT EXISTS consent_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    recipient_e164 VARCHAR(16) NOT NULL
        CHECK (recipient_e164 ~ '^\+48[1-9][0-9]{8}$'),
    purpose VARCHAR(24) NOT NULL
        CHECK (purpose IN ('MARKETING', 'SERVICE', 'VOICE_RECORDING')),
    event_type VARCHAR(16) NOT NULL
        CHECK (event_type IN ('GRANTED', 'WITHDRAWN')),
    legal_basis VARCHAR(40),
    source VARCHAR(80) NOT NULL,
    evidence_reference VARCHAR(256),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_consent_events_history
    ON consent_events (tenant_id, recipient_e164, purpose, occurred_at DESC);

CREATE OR REPLACE FUNCTION prevent_consent_event_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $consent_guard$
BEGIN
    RAISE EXCEPTION 'consent_events is append-only';
END;
$consent_guard$;

DROP TRIGGER IF EXISTS trg_consent_events_append_only ON consent_events;
CREATE TRIGGER trg_consent_events_append_only
BEFORE UPDATE OR DELETE ON consent_events
FOR EACH ROW
EXECUTE FUNCTION prevent_consent_event_mutation();

DROP TRIGGER IF EXISTS trg_consent_events_no_truncate ON consent_events;
CREATE TRIGGER trg_consent_events_no_truncate
BEFORE TRUNCATE ON consent_events
FOR EACH STATEMENT
EXECUTE FUNCTION prevent_consent_event_mutation();

CREATE TABLE IF NOT EXISTS opt_outs (
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    recipient_e164 VARCHAR(16) NOT NULL
        CHECK (recipient_e164 ~ '^\+48[1-9][0-9]{8}$'),
    source VARCHAR(24) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, recipient_e164)
);

-- 4. SMS MT/MO records. api_idempotency is the single source of truth for
-- request replay protection; do not duplicate it with a second message key.
CREATE TABLE IF NOT EXISTS sms_messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    thread_id UUID NOT NULL,
    direction VARCHAR(2) NOT NULL CHECK (direction IN ('MT', 'MO')),
    number_id UUID NOT NULL REFERENCES number_pool(id),
    remote_e164 VARCHAR(16) NOT NULL
        CHECK (remote_e164 ~ '^\+48[1-9][0-9]{8}$'),
    body TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 6120),
    encoding VARCHAR(8) NOT NULL CHECK (encoding IN ('GSM7', 'UCS2')),
    parts_count SMALLINT NOT NULL DEFAULT 1
        CHECK (parts_count BETWEEN 1 AND 10),
    agg_status VARCHAR(20) NOT NULL DEFAULT 'QUEUED'
        CHECK (agg_status IN (
            'QUEUED', 'SENT', 'ENROUTE', 'DELIVRD', 'PARTIAL',
            'UNDELIV', 'EXPIRED', 'UNKNOWN', 'FAILED', 'RECEIVED'
        )),
    provider_message_id VARCHAR(128),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finalized_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_sms_thread
    ON sms_messages (tenant_id, thread_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_sms_remote_thread
    ON sms_messages (tenant_id, remote_e164, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_sms_age
    ON sms_messages (agg_status, created_at);
CREATE INDEX IF NOT EXISTS ix_sms_number_day
    ON sms_messages (number_id, created_at);

-- 5. Per-segment DLR correlation. SMSC IDs are unique per carrier; Jasmin ID
-- is retained separately for diagnostics and provider-side correlation.
CREATE TABLE IF NOT EXISTS sms_parts_dlr (
    id BIGSERIAL PRIMARY KEY,
    message_id UUID NOT NULL REFERENCES sms_messages(id) ON DELETE CASCADE,
    part_seq SMALLINT NOT NULL CHECK (part_seq BETWEEN 1 AND 10),
    carrier_id VARCHAR(32) NOT NULL,
    jasmin_msg_id VARCHAR(128),
    smsc_msg_id VARCHAR(128),
    dlr_state VARCHAR(20) NOT NULL DEFAULT 'ENROUTE'
        CHECK (dlr_state IN (
            'QUEUED', 'SENT', 'ENROUTE', 'DELIVRD',
            'UNDELIV', 'EXPIRED', 'REJECTD', 'UNKNOWN'
        )),
    network_err VARCHAR(32),
    raw_dlr_payload TEXT,
    submitted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    done_at TIMESTAMPTZ,
    UNIQUE (carrier_id, smsc_msg_id),
    UNIQUE (message_id, part_seq)
);

CREATE INDEX IF NOT EXISTS ix_dlr_message
    ON sms_parts_dlr (message_id, part_seq);
CREATE INDEX IF NOT EXISTS ix_dlr_jasmin_id
    ON sms_parts_dlr (jasmin_msg_id)
    WHERE jasmin_msg_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_dlr_state_time
    ON sms_parts_dlr (dlr_state, submitted_at);

-- 6. Voice CDR. Recording URI is metadata only; access control and retention
-- for the actual recording object must be enforced outside this schema.
CREATE TABLE IF NOT EXISTS voice_cdrs (
    call_uuid UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    number_id UUID NOT NULL REFERENCES number_pool(id),
    direction VARCHAR(8) NOT NULL
        CHECK (direction IN ('OUTBOUND', 'INBOUND')),
    origination_status VARCHAR(16) NOT NULL DEFAULT 'ACCEPTED'
        CHECK (origination_status IN ('ORIGINATING', 'ACCEPTED', 'FAILED', 'UNKNOWN')),
    caller_e164 VARCHAR(16) NOT NULL
        CHECK (caller_e164 ~ '^\+48[1-9][0-9]{8}$'),
    callee_e164 VARCHAR(16) NOT NULL
        CHECK (callee_e164 ~ '^\+48[1-9][0-9]{8}$'),
    sip_hangup_code SMALLINT CHECK (sip_hangup_code BETWEEN 100 AND 699),
    billsec INT NOT NULL DEFAULT 0 CHECK (billsec >= 0),
    recording_uri TEXT,
    consent_basis VARCHAR(32),
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at TIMESTAMPTZ,
    CHECK (ended_at IS NULL OR ended_at >= started_at)
);

CREATE INDEX IF NOT EXISTS ix_cdr_started
    ON voice_cdrs (tenant_id, started_at DESC);

-- 7. Durable API idempotency. A unique tenant/key pair serializes concurrent
-- retries; the application additionally takes a transaction advisory lock.
CREATE TABLE IF NOT EXISTS api_idempotency (
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    idempotency_key VARCHAR(128) NOT NULL
        CHECK (length(idempotency_key) BETWEEN 1 AND 128),
    request_hash CHAR(64) NOT NULL
        CHECK (request_hash ~ '^[0-9a-f]{64}$'),
    response_json JSONB,
    status VARCHAR(16) NOT NULL DEFAULT 'IN_PROGRESS'
        CHECK (status IN ('IN_PROGRESS', 'COMPLETED', 'FAILED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, idempotency_key),
    CHECK (status <> 'COMPLETED' OR response_json IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS ix_idempotency_created
    ON api_idempotency (created_at);


-- Durable transactional outbox for asynchronous SMS submission.
CREATE TABLE IF NOT EXISTS sms_outbound_outbox (
    message_id UUID PRIMARY KEY REFERENCES sms_messages(id) ON DELETE CASCADE,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    idempotency_key VARCHAR(128) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'BLOCKED'
        CHECK (status IN ('BLOCKED', 'PENDING', 'PUBLISHED', 'PROCESSING',
                          'SUBMITTED', 'FAILED', 'UNKNOWN')),
    attempts SMALLINT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    webhook_url TEXT,
    last_error_code VARCHAR(64),
    published_at TIMESTAMPTZ,
    processing_started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, idempotency_key)
        REFERENCES api_idempotency(tenant_id, idempotency_key) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_sms_outbound_pending
    ON sms_outbound_outbox (created_at, message_id)
    WHERE status = 'PENDING';
CREATE INDEX IF NOT EXISTS ix_sms_outbound_stale
    ON sms_outbound_outbox (status, updated_at)
    WHERE status IN ('BLOCKED', 'PROCESSING');

-- 8. Transactional webhook outbox. The delivery worker must enforce HTTPS,
-- revalidate DNS/IP at delivery time, use bounded retries and redact errors.
CREATE TABLE IF NOT EXISTS webhook_outbox (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    event_type VARCHAR(64) NOT NULL,
    destination_url TEXT NOT NULL,
    payload JSONB NOT NULL,
    attempts SMALLINT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    delivered_at TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_webhook_pending
    ON webhook_outbox (next_attempt_at, created_at)
    WHERE delivered_at IS NULL;

-- Backward-compatible additions for installations whose tables were created
-- from an earlier version of this schema. The original init script is not a
-- migration runner; review existing data before adding new constraints.
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS verification_reference VARCHAR(128);
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS daily_sms_sent INT NOT NULL DEFAULT 0
        CHECK (daily_sms_sent >= 0);
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS last_reset_date DATE NOT NULL DEFAULT CURRENT_DATE;
ALTER TABLE sms_parts_dlr
    ADD COLUMN IF NOT EXISTS jasmin_msg_id VARCHAR(128);
ALTER TABLE sms_parts_dlr
    ADD COLUMN IF NOT EXISTS raw_dlr_payload TEXT;

CREATE INDEX IF NOT EXISTS ix_dlr_jasmin_id
    ON sms_parts_dlr (jasmin_msg_id)
    WHERE jasmin_msg_id IS NOT NULL;

-- Keep both the historical local tenant and the current .env.example tenant.
INSERT INTO tenants (id, name)
VALUES
    ('00000000-0000-4000-8000-000000000001', 'Local development tenant'),
    ('11111111-1111-1111-1111-111111111111', 'SMS gateway development tenant')
ON CONFLICT (id) DO NOTHING;


-- 9. Short-lived SIP Digest credentials for Kamailio WSS registration.
-- The backend stores only HA1/HA1b hashes; plaintext passwords are never persisted.
CREATE TABLE IF NOT EXISTS sip_agent_credentials (
    username VARCHAR(64) NOT NULL,
    domain VARCHAR(253) NOT NULL,
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    ha1 CHAR(32) NOT NULL CHECK (ha1 ~ '^[0-9a-f]{32}-- verified by an operator workflow before it can carry production traffic.
),
    purpose VARCHAR(24) NOT NULL
        CHECK (purpose IN ('MARKETING', 'SERVICE', 'VOICE_RECORDING')),
    event_type VARCHAR(16) NOT NULL
        CHECK (event_type IN ('GRANTED', 'WITHDRAWN')),
    legal_basis VARCHAR(40),
    source VARCHAR(80) NOT NULL,
    evidence_reference VARCHAR(256),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_consent_events_history
    ON consent_events (tenant_id, recipient_e164, purpose, occurred_at DESC);

CREATE TABLE IF NOT EXISTS opt_outs (
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    recipient_e164 VARCHAR(16) NOT NULL
        CHECK (recipient_e164 ~ '^\+48[1-9][0-9]{8}$'),
    source VARCHAR(24) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, recipient_e164)
);

-- 4. SMS MT/MO records. api_idempotency is the single source of truth for
-- request replay protection; do not duplicate it with a second message key.
CREATE TABLE IF NOT EXISTS sms_messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    thread_id UUID NOT NULL,
    direction VARCHAR(2) NOT NULL CHECK (direction IN ('MT', 'MO')),
    number_id UUID NOT NULL REFERENCES number_pool(id),
    remote_e164 VARCHAR(16) NOT NULL
        CHECK (remote_e164 ~ '^\+48[1-9][0-9]{8}$'),
    body TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 6120),
    encoding VARCHAR(8) NOT NULL CHECK (encoding IN ('GSM7', 'UCS2')),
    parts_count SMALLINT NOT NULL DEFAULT 1
        CHECK (parts_count BETWEEN 1 AND 10),
    agg_status VARCHAR(20) NOT NULL DEFAULT 'QUEUED'
        CHECK (agg_status IN (
            'QUEUED', 'SENT', 'ENROUTE', 'DELIVRD', 'PARTIAL',
            'UNDELIV', 'EXPIRED', 'UNKNOWN', 'FAILED', 'RECEIVED'
        )),
    provider_message_id VARCHAR(128),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finalized_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_sms_thread
    ON sms_messages (tenant_id, thread_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_sms_remote_thread
    ON sms_messages (tenant_id, remote_e164, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_sms_age
    ON sms_messages (agg_status, created_at);
CREATE INDEX IF NOT EXISTS ix_sms_number_day
    ON sms_messages (number_id, created_at);

-- 5. Per-segment DLR correlation. SMSC IDs are unique per carrier; Jasmin ID
-- is retained separately for diagnostics and provider-side correlation.
CREATE TABLE IF NOT EXISTS sms_parts_dlr (
    id BIGSERIAL PRIMARY KEY,
    message_id UUID NOT NULL REFERENCES sms_messages(id) ON DELETE CASCADE,
    part_seq SMALLINT NOT NULL CHECK (part_seq BETWEEN 1 AND 10),
    carrier_id VARCHAR(32) NOT NULL,
    jasmin_msg_id VARCHAR(128),
    smsc_msg_id VARCHAR(128),
    dlr_state VARCHAR(20) NOT NULL DEFAULT 'ENROUTE'
        CHECK (dlr_state IN (
            'QUEUED', 'SENT', 'ENROUTE', 'DELIVRD',
            'UNDELIV', 'EXPIRED', 'REJECTD', 'UNKNOWN'
        )),
    network_err VARCHAR(32),
    raw_dlr_payload TEXT,
    submitted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    done_at TIMESTAMPTZ,
    UNIQUE (carrier_id, smsc_msg_id),
    UNIQUE (message_id, part_seq)
);

CREATE INDEX IF NOT EXISTS ix_dlr_message
    ON sms_parts_dlr (message_id, part_seq);
CREATE INDEX IF NOT EXISTS ix_dlr_jasmin_id
    ON sms_parts_dlr (jasmin_msg_id)
    WHERE jasmin_msg_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_dlr_state_time
    ON sms_parts_dlr (dlr_state, submitted_at);

-- 6. Voice CDR. Recording URI is metadata only; access control and retention
-- for the actual recording object must be enforced outside this schema.
CREATE TABLE IF NOT EXISTS voice_cdrs (
    call_uuid UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    number_id UUID NOT NULL REFERENCES number_pool(id),
    direction VARCHAR(8) NOT NULL
        CHECK (direction IN ('OUTBOUND', 'INBOUND')),
    caller_e164 VARCHAR(16) NOT NULL
        CHECK (caller_e164 ~ '^\+48[1-9][0-9]{8}$'),
    callee_e164 VARCHAR(16) NOT NULL
        CHECK (callee_e164 ~ '^\+48[1-9][0-9]{8}$'),
    sip_hangup_code SMALLINT CHECK (sip_hangup_code BETWEEN 100 AND 699),
    billsec INT NOT NULL DEFAULT 0 CHECK (billsec >= 0),
    recording_uri TEXT,
    consent_basis VARCHAR(32),
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at TIMESTAMPTZ,
    CHECK (ended_at IS NULL OR ended_at >= started_at)
);

CREATE INDEX IF NOT EXISTS ix_cdr_started
    ON voice_cdrs (tenant_id, started_at DESC);

-- 7. Durable API idempotency. A unique tenant/key pair serializes concurrent
-- retries; the application additionally takes a transaction advisory lock.
CREATE TABLE IF NOT EXISTS api_idempotency (
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    idempotency_key VARCHAR(128) NOT NULL
        CHECK (length(idempotency_key) BETWEEN 1 AND 128),
    request_hash CHAR(64) NOT NULL
        CHECK (request_hash ~ '^[0-9a-f]{64}$'),
    response_json JSONB,
    status VARCHAR(16) NOT NULL DEFAULT 'IN_PROGRESS'
        CHECK (status IN ('IN_PROGRESS', 'COMPLETED', 'FAILED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, idempotency_key),
    CHECK (status <> 'COMPLETED' OR response_json IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS ix_idempotency_created
    ON api_idempotency (created_at);


-- Durable transactional outbox for asynchronous SMS submission.
CREATE TABLE IF NOT EXISTS sms_outbound_outbox (
    message_id UUID PRIMARY KEY REFERENCES sms_messages(id) ON DELETE CASCADE,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    idempotency_key VARCHAR(128) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'BLOCKED'
        CHECK (status IN ('BLOCKED', 'PENDING', 'PUBLISHED', 'PROCESSING',
                          'SUBMITTED', 'FAILED', 'UNKNOWN')),
    attempts SMALLINT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    webhook_url TEXT,
    last_error_code VARCHAR(64),
    published_at TIMESTAMPTZ,
    processing_started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, idempotency_key)
        REFERENCES api_idempotency(tenant_id, idempotency_key) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_sms_outbound_pending
    ON sms_outbound_outbox (created_at, message_id)
    WHERE status = 'PENDING';
CREATE INDEX IF NOT EXISTS ix_sms_outbound_stale
    ON sms_outbound_outbox (status, updated_at)
    WHERE status IN ('BLOCKED', 'PROCESSING');

-- 8. Transactional webhook outbox. The delivery worker must enforce HTTPS,
-- revalidate DNS/IP at delivery time, use bounded retries and redact errors.
CREATE TABLE IF NOT EXISTS webhook_outbox (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    event_type VARCHAR(64) NOT NULL,
    destination_url TEXT NOT NULL,
    payload JSONB NOT NULL,
    attempts SMALLINT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    delivered_at TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_webhook_pending
    ON webhook_outbox (next_attempt_at, created_at)
    WHERE delivered_at IS NULL;

-- Backward-compatible additions for installations whose tables were created
-- from an earlier version of this schema. The original init script is not a
-- migration runner; review existing data before adding new constraints.
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS verification_reference VARCHAR(128);
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS daily_sms_sent INT NOT NULL DEFAULT 0
        CHECK (daily_sms_sent >= 0);
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS last_reset_date DATE NOT NULL DEFAULT CURRENT_DATE;
ALTER TABLE sms_parts_dlr
    ADD COLUMN IF NOT EXISTS jasmin_msg_id VARCHAR(128);
ALTER TABLE sms_parts_dlr
    ADD COLUMN IF NOT EXISTS raw_dlr_payload TEXT;

CREATE INDEX IF NOT EXISTS ix_dlr_jasmin_id
    ON sms_parts_dlr (jasmin_msg_id)
    WHERE jasmin_msg_id IS NOT NULL;

-- Keep both the historical local tenant and the current .env.example tenant.
INSERT INTO tenants (id, name)
VALUES
    ('00000000-0000-4000-8000-000000000001', 'Local development tenant'),
    ('11111111-1111-1111-1111-111111111111', 'SMS gateway development tenant')
ON CONFLICT (id) DO NOTHING;

-- No DID fixtures are inserted. A +48 number must be provisioned and
-- verified by an operator workflow before it can carry production traffic.
),
    ha1b CHAR(32) NOT NULL CHECK (ha1b ~ '^[0-9a-f]{32}-- verified by an operator workflow before it can carry production traffic.
),
    purpose VARCHAR(24) NOT NULL
        CHECK (purpose IN ('MARKETING', 'SERVICE', 'VOICE_RECORDING')),
    event_type VARCHAR(16) NOT NULL
        CHECK (event_type IN ('GRANTED', 'WITHDRAWN')),
    legal_basis VARCHAR(40),
    source VARCHAR(80) NOT NULL,
    evidence_reference VARCHAR(256),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_consent_events_history
    ON consent_events (tenant_id, recipient_e164, purpose, occurred_at DESC);

CREATE TABLE IF NOT EXISTS opt_outs (
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    recipient_e164 VARCHAR(16) NOT NULL
        CHECK (recipient_e164 ~ '^\+48[1-9][0-9]{8}$'),
    source VARCHAR(24) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, recipient_e164)
);

-- 4. SMS MT/MO records. api_idempotency is the single source of truth for
-- request replay protection; do not duplicate it with a second message key.
CREATE TABLE IF NOT EXISTS sms_messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    thread_id UUID NOT NULL,
    direction VARCHAR(2) NOT NULL CHECK (direction IN ('MT', 'MO')),
    number_id UUID NOT NULL REFERENCES number_pool(id),
    remote_e164 VARCHAR(16) NOT NULL
        CHECK (remote_e164 ~ '^\+48[1-9][0-9]{8}$'),
    body TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 6120),
    encoding VARCHAR(8) NOT NULL CHECK (encoding IN ('GSM7', 'UCS2')),
    parts_count SMALLINT NOT NULL DEFAULT 1
        CHECK (parts_count BETWEEN 1 AND 10),
    agg_status VARCHAR(20) NOT NULL DEFAULT 'QUEUED'
        CHECK (agg_status IN (
            'QUEUED', 'SENT', 'ENROUTE', 'DELIVRD', 'PARTIAL',
            'UNDELIV', 'EXPIRED', 'UNKNOWN', 'FAILED', 'RECEIVED'
        )),
    provider_message_id VARCHAR(128),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finalized_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_sms_thread
    ON sms_messages (tenant_id, thread_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_sms_remote_thread
    ON sms_messages (tenant_id, remote_e164, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_sms_age
    ON sms_messages (agg_status, created_at);
CREATE INDEX IF NOT EXISTS ix_sms_number_day
    ON sms_messages (number_id, created_at);

-- 5. Per-segment DLR correlation. SMSC IDs are unique per carrier; Jasmin ID
-- is retained separately for diagnostics and provider-side correlation.
CREATE TABLE IF NOT EXISTS sms_parts_dlr (
    id BIGSERIAL PRIMARY KEY,
    message_id UUID NOT NULL REFERENCES sms_messages(id) ON DELETE CASCADE,
    part_seq SMALLINT NOT NULL CHECK (part_seq BETWEEN 1 AND 10),
    carrier_id VARCHAR(32) NOT NULL,
    jasmin_msg_id VARCHAR(128),
    smsc_msg_id VARCHAR(128),
    dlr_state VARCHAR(20) NOT NULL DEFAULT 'ENROUTE'
        CHECK (dlr_state IN (
            'QUEUED', 'SENT', 'ENROUTE', 'DELIVRD',
            'UNDELIV', 'EXPIRED', 'REJECTD', 'UNKNOWN'
        )),
    network_err VARCHAR(32),
    raw_dlr_payload TEXT,
    submitted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    done_at TIMESTAMPTZ,
    UNIQUE (carrier_id, smsc_msg_id),
    UNIQUE (message_id, part_seq)
);

CREATE INDEX IF NOT EXISTS ix_dlr_message
    ON sms_parts_dlr (message_id, part_seq);
CREATE INDEX IF NOT EXISTS ix_dlr_jasmin_id
    ON sms_parts_dlr (jasmin_msg_id)
    WHERE jasmin_msg_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_dlr_state_time
    ON sms_parts_dlr (dlr_state, submitted_at);

-- 6. Voice CDR. Recording URI is metadata only; access control and retention
-- for the actual recording object must be enforced outside this schema.
CREATE TABLE IF NOT EXISTS voice_cdrs (
    call_uuid UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    number_id UUID NOT NULL REFERENCES number_pool(id),
    direction VARCHAR(8) NOT NULL
        CHECK (direction IN ('OUTBOUND', 'INBOUND')),
    caller_e164 VARCHAR(16) NOT NULL
        CHECK (caller_e164 ~ '^\+48[1-9][0-9]{8}$'),
    callee_e164 VARCHAR(16) NOT NULL
        CHECK (callee_e164 ~ '^\+48[1-9][0-9]{8}$'),
    sip_hangup_code SMALLINT CHECK (sip_hangup_code BETWEEN 100 AND 699),
    billsec INT NOT NULL DEFAULT 0 CHECK (billsec >= 0),
    recording_uri TEXT,
    consent_basis VARCHAR(32),
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at TIMESTAMPTZ,
    CHECK (ended_at IS NULL OR ended_at >= started_at)
);

CREATE INDEX IF NOT EXISTS ix_cdr_started
    ON voice_cdrs (tenant_id, started_at DESC);

-- 7. Durable API idempotency. A unique tenant/key pair serializes concurrent
-- retries; the application additionally takes a transaction advisory lock.
CREATE TABLE IF NOT EXISTS api_idempotency (
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    idempotency_key VARCHAR(128) NOT NULL
        CHECK (length(idempotency_key) BETWEEN 1 AND 128),
    request_hash CHAR(64) NOT NULL
        CHECK (request_hash ~ '^[0-9a-f]{64}$'),
    response_json JSONB,
    status VARCHAR(16) NOT NULL DEFAULT 'IN_PROGRESS'
        CHECK (status IN ('IN_PROGRESS', 'COMPLETED', 'FAILED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, idempotency_key),
    CHECK (status <> 'COMPLETED' OR response_json IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS ix_idempotency_created
    ON api_idempotency (created_at);


-- Durable transactional outbox for asynchronous SMS submission.
CREATE TABLE IF NOT EXISTS sms_outbound_outbox (
    message_id UUID PRIMARY KEY REFERENCES sms_messages(id) ON DELETE CASCADE,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    idempotency_key VARCHAR(128) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'BLOCKED'
        CHECK (status IN ('BLOCKED', 'PENDING', 'PUBLISHED', 'PROCESSING',
                          'SUBMITTED', 'FAILED', 'UNKNOWN')),
    attempts SMALLINT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    webhook_url TEXT,
    last_error_code VARCHAR(64),
    published_at TIMESTAMPTZ,
    processing_started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, idempotency_key)
        REFERENCES api_idempotency(tenant_id, idempotency_key) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_sms_outbound_pending
    ON sms_outbound_outbox (created_at, message_id)
    WHERE status = 'PENDING';
CREATE INDEX IF NOT EXISTS ix_sms_outbound_stale
    ON sms_outbound_outbox (status, updated_at)
    WHERE status IN ('BLOCKED', 'PROCESSING');

-- 8. Transactional webhook outbox. The delivery worker must enforce HTTPS,
-- revalidate DNS/IP at delivery time, use bounded retries and redact errors.
CREATE TABLE IF NOT EXISTS webhook_outbox (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    event_type VARCHAR(64) NOT NULL,
    destination_url TEXT NOT NULL,
    payload JSONB NOT NULL,
    attempts SMALLINT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    delivered_at TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_webhook_pending
    ON webhook_outbox (next_attempt_at, created_at)
    WHERE delivered_at IS NULL;

-- Backward-compatible additions for installations whose tables were created
-- from an earlier version of this schema. The original init script is not a
-- migration runner; review existing data before adding new constraints.
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS verification_reference VARCHAR(128);
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS daily_sms_sent INT NOT NULL DEFAULT 0
        CHECK (daily_sms_sent >= 0);
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS last_reset_date DATE NOT NULL DEFAULT CURRENT_DATE;
ALTER TABLE sms_parts_dlr
    ADD COLUMN IF NOT EXISTS jasmin_msg_id VARCHAR(128);
ALTER TABLE sms_parts_dlr
    ADD COLUMN IF NOT EXISTS raw_dlr_payload TEXT;

CREATE INDEX IF NOT EXISTS ix_dlr_jasmin_id
    ON sms_parts_dlr (jasmin_msg_id)
    WHERE jasmin_msg_id IS NOT NULL;

-- Keep both the historical local tenant and the current .env.example tenant.
INSERT INTO tenants (id, name)
VALUES
    ('00000000-0000-4000-8000-000000000001', 'Local development tenant'),
    ('11111111-1111-1111-1111-111111111111', 'SMS gateway development tenant')
ON CONFLICT (id) DO NOTHING;

-- No DID fixtures are inserted. A +48 number must be provisioned and
-- verified by an operator workflow before it can carry production traffic.
),
    expires_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (username, domain)
);

CREATE INDEX IF NOT EXISTS ix_sip_agent_credentials_expiry
    ON sip_agent_credentials (expires_at);

CREATE OR REPLACE VIEW sip_subscriber_active
WITH (security_barrier = true)
AS
SELECT
    username,
    domain,
    ''::VARCHAR(64) AS password,
    ha1,
    ha1b
FROM sip_agent_credentials
WHERE expires_at > now();

COMMENT ON TABLE sip_agent_credentials IS
    'Short-lived SIP Digest HA1 credentials issued by the API; no plaintext SIP password is stored.';
COMMENT ON VIEW sip_subscriber_active IS
    'Kamailio auth_db read-only view exposing only non-expired SIP Digest credentials.';

-- No DID fixtures are inserted. A +48 number must be provisioned and
-- verified by an operator workflow before it can carry production traffic.
),
    purpose VARCHAR(24) NOT NULL
        CHECK (purpose IN ('MARKETING', 'SERVICE', 'VOICE_RECORDING')),
    event_type VARCHAR(16) NOT NULL
        CHECK (event_type IN ('GRANTED', 'WITHDRAWN')),
    legal_basis VARCHAR(40),
    source VARCHAR(80) NOT NULL,
    evidence_reference VARCHAR(256),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_consent_events_history
    ON consent_events (tenant_id, recipient_e164, purpose, occurred_at DESC);

CREATE TABLE IF NOT EXISTS opt_outs (
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    recipient_e164 VARCHAR(16) NOT NULL
        CHECK (recipient_e164 ~ '^\+48[1-9][0-9]{8}$'),
    source VARCHAR(24) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, recipient_e164)
);

-- 4. SMS MT/MO records. api_idempotency is the single source of truth for
-- request replay protection; do not duplicate it with a second message key.
CREATE TABLE IF NOT EXISTS sms_messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    thread_id UUID NOT NULL,
    direction VARCHAR(2) NOT NULL CHECK (direction IN ('MT', 'MO')),
    number_id UUID NOT NULL REFERENCES number_pool(id),
    remote_e164 VARCHAR(16) NOT NULL
        CHECK (remote_e164 ~ '^\+48[1-9][0-9]{8}$'),
    body TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 6120),
    encoding VARCHAR(8) NOT NULL CHECK (encoding IN ('GSM7', 'UCS2')),
    parts_count SMALLINT NOT NULL DEFAULT 1
        CHECK (parts_count BETWEEN 1 AND 10),
    agg_status VARCHAR(20) NOT NULL DEFAULT 'QUEUED'
        CHECK (agg_status IN (
            'QUEUED', 'SENT', 'ENROUTE', 'DELIVRD', 'PARTIAL',
            'UNDELIV', 'EXPIRED', 'UNKNOWN', 'FAILED', 'RECEIVED'
        )),
    provider_message_id VARCHAR(128),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finalized_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_sms_thread
    ON sms_messages (tenant_id, thread_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_sms_remote_thread
    ON sms_messages (tenant_id, remote_e164, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_sms_age
    ON sms_messages (agg_status, created_at);
CREATE INDEX IF NOT EXISTS ix_sms_number_day
    ON sms_messages (number_id, created_at);

-- 5. Per-segment DLR correlation. SMSC IDs are unique per carrier; Jasmin ID
-- is retained separately for diagnostics and provider-side correlation.
CREATE TABLE IF NOT EXISTS sms_parts_dlr (
    id BIGSERIAL PRIMARY KEY,
    message_id UUID NOT NULL REFERENCES sms_messages(id) ON DELETE CASCADE,
    part_seq SMALLINT NOT NULL CHECK (part_seq BETWEEN 1 AND 10),
    carrier_id VARCHAR(32) NOT NULL,
    jasmin_msg_id VARCHAR(128),
    smsc_msg_id VARCHAR(128),
    dlr_state VARCHAR(20) NOT NULL DEFAULT 'ENROUTE'
        CHECK (dlr_state IN (
            'QUEUED', 'SENT', 'ENROUTE', 'DELIVRD',
            'UNDELIV', 'EXPIRED', 'REJECTD', 'UNKNOWN'
        )),
    network_err VARCHAR(32),
    raw_dlr_payload TEXT,
    submitted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    done_at TIMESTAMPTZ,
    UNIQUE (carrier_id, smsc_msg_id),
    UNIQUE (message_id, part_seq)
);

CREATE INDEX IF NOT EXISTS ix_dlr_message
    ON sms_parts_dlr (message_id, part_seq);
CREATE INDEX IF NOT EXISTS ix_dlr_jasmin_id
    ON sms_parts_dlr (jasmin_msg_id)
    WHERE jasmin_msg_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_dlr_state_time
    ON sms_parts_dlr (dlr_state, submitted_at);

-- 6. Voice CDR. Recording URI is metadata only; access control and retention
-- for the actual recording object must be enforced outside this schema.
CREATE TABLE IF NOT EXISTS voice_cdrs (
    call_uuid UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    number_id UUID NOT NULL REFERENCES number_pool(id),
    direction VARCHAR(8) NOT NULL
        CHECK (direction IN ('OUTBOUND', 'INBOUND')),
    caller_e164 VARCHAR(16) NOT NULL
        CHECK (caller_e164 ~ '^\+48[1-9][0-9]{8}$'),
    callee_e164 VARCHAR(16) NOT NULL
        CHECK (callee_e164 ~ '^\+48[1-9][0-9]{8}$'),
    sip_hangup_code SMALLINT CHECK (sip_hangup_code BETWEEN 100 AND 699),
    billsec INT NOT NULL DEFAULT 0 CHECK (billsec >= 0),
    recording_uri TEXT,
    consent_basis VARCHAR(32),
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at TIMESTAMPTZ,
    CHECK (ended_at IS NULL OR ended_at >= started_at)
);

CREATE INDEX IF NOT EXISTS ix_cdr_started
    ON voice_cdrs (tenant_id, started_at DESC);

-- 7. Durable API idempotency. A unique tenant/key pair serializes concurrent
-- retries; the application additionally takes a transaction advisory lock.
CREATE TABLE IF NOT EXISTS api_idempotency (
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    idempotency_key VARCHAR(128) NOT NULL
        CHECK (length(idempotency_key) BETWEEN 1 AND 128),
    request_hash CHAR(64) NOT NULL
        CHECK (request_hash ~ '^[0-9a-f]{64}$'),
    response_json JSONB,
    status VARCHAR(16) NOT NULL DEFAULT 'IN_PROGRESS'
        CHECK (status IN ('IN_PROGRESS', 'COMPLETED', 'FAILED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, idempotency_key),
    CHECK (status <> 'COMPLETED' OR response_json IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS ix_idempotency_created
    ON api_idempotency (created_at);


-- Durable transactional outbox for asynchronous SMS submission.
CREATE TABLE IF NOT EXISTS sms_outbound_outbox (
    message_id UUID PRIMARY KEY REFERENCES sms_messages(id) ON DELETE CASCADE,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    idempotency_key VARCHAR(128) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'BLOCKED'
        CHECK (status IN ('BLOCKED', 'PENDING', 'PUBLISHED', 'PROCESSING',
                          'SUBMITTED', 'FAILED', 'UNKNOWN')),
    attempts SMALLINT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    webhook_url TEXT,
    last_error_code VARCHAR(64),
    published_at TIMESTAMPTZ,
    processing_started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, idempotency_key)
        REFERENCES api_idempotency(tenant_id, idempotency_key) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_sms_outbound_pending
    ON sms_outbound_outbox (created_at, message_id)
    WHERE status = 'PENDING';
CREATE INDEX IF NOT EXISTS ix_sms_outbound_stale
    ON sms_outbound_outbox (status, updated_at)
    WHERE status IN ('BLOCKED', 'PROCESSING');

-- 8. Transactional webhook outbox. The delivery worker must enforce HTTPS,
-- revalidate DNS/IP at delivery time, use bounded retries and redact errors.
CREATE TABLE IF NOT EXISTS webhook_outbox (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    event_type VARCHAR(64) NOT NULL,
    destination_url TEXT NOT NULL,
    payload JSONB NOT NULL,
    attempts SMALLINT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    delivered_at TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_webhook_pending
    ON webhook_outbox (next_attempt_at, created_at)
    WHERE delivered_at IS NULL;

-- Backward-compatible additions for installations whose tables were created
-- from an earlier version of this schema. The original init script is not a
-- migration runner; review existing data before adding new constraints.
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS verification_reference VARCHAR(128);
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS daily_sms_sent INT NOT NULL DEFAULT 0
        CHECK (daily_sms_sent >= 0);
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS last_reset_date DATE NOT NULL DEFAULT CURRENT_DATE;
ALTER TABLE sms_parts_dlr
    ADD COLUMN IF NOT EXISTS jasmin_msg_id VARCHAR(128);
ALTER TABLE sms_parts_dlr
    ADD COLUMN IF NOT EXISTS raw_dlr_payload TEXT;

CREATE INDEX IF NOT EXISTS ix_dlr_jasmin_id
    ON sms_parts_dlr (jasmin_msg_id)
    WHERE jasmin_msg_id IS NOT NULL;

-- Keep both the historical local tenant and the current .env.example tenant.
INSERT INTO tenants (id, name)
VALUES
    ('00000000-0000-4000-8000-000000000001', 'Local development tenant'),
    ('11111111-1111-1111-1111-111111111111', 'SMS gateway development tenant')
ON CONFLICT (id) DO NOTHING;

-- No DID fixtures are inserted. A +48 number must be provisioned and
-- verified by an operator workflow before it can carry production traffic.


-- Keep fresh installations aligned with migration 0010.
-- Android SIM Gateway device registry, SIM pool, webhook inbox and cost ledger.
-- Safe to apply repeatedly. Existing SMPP rows remain on the SMPP transport.

CREATE TABLE IF NOT EXISTS gateway_devices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    display_name VARCHAR(80) NOT NULL,
    api_mode VARCHAR(12) NOT NULL CHECK (api_mode IN ('LOCAL', 'PRIVATE')),
    api_base_url TEXT NOT NULL,
    auth_username VARCHAR(128) NOT NULL,
    auth_password_ciphertext BYTEA NOT NULL,
    webhook_signing_key_ciphertext BYTEA NOT NULL,
    provider_device_id VARCHAR(96),
    status VARCHAR(16) NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'ONLINE', 'OFFLINE', 'QUARANTINE', 'DISABLED')),
    last_seen_at TIMESTAMPTZ,
    last_health_check_at TIMESTAMPTZ,
    last_health_ok_at TIMESTAMPTZ,
    last_error_code VARCHAR(64),
    registered_webhooks JSONB NOT NULL DEFAULT '[]'::jsonb
        CHECK (jsonb_typeof(registered_webhooks) = 'array'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_gateway_device_provider_id
    ON gateway_devices (tenant_id, provider_device_id)
    WHERE provider_device_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_gateway_devices_health
    ON gateway_devices (status, last_health_check_at);

CREATE TABLE IF NOT EXISTS gateway_sims (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    gateway_device_id UUID NOT NULL REFERENCES gateway_devices(id) ON DELETE CASCADE,
    sim_number SMALLINT NOT NULL CHECK (sim_number BETWEEN 1 AND 3),
    slot_index SMALLINT NOT NULL CHECK (slot_index BETWEEN 0 AND 2),
    phone_number VARCHAR(16)
        CHECK (phone_number IS NULL OR phone_number ~ '^\+48[1-9][0-9]{8}$'),
    carrier_name VARCHAR(80),
    iccid_last4 CHAR(4),
    iccid_fingerprint CHAR(64)
        CHECK (iccid_fingerprint IS NULL OR iccid_fingerprint ~ '^[0-9a-f]{64}$'),
    status VARCHAR(16) NOT NULL DEFAULT 'OFFLINE'
        CHECK (status IN ('ACTIVE', 'OFFLINE', 'QUARANTINE', 'DISABLED')),
    daily_sms_cap INT NOT NULL DEFAULT 2000 CHECK (daily_sms_cap BETWEEN 1 AND 500000),
    daily_sms_sent INT NOT NULL DEFAULT 0 CHECK (daily_sms_sent >= 0),
    last_reset_date DATE NOT NULL DEFAULT CURRENT_DATE,
    monthly_cost_micropln BIGINT NOT NULL DEFAULT 0 CHECK (monthly_cost_micropln >= 0),
    sms_cost_micropln BIGINT NOT NULL DEFAULT 0 CHECK (sms_cost_micropln >= 0),
    last_seen_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (gateway_device_id, sim_number),
    UNIQUE (gateway_device_id, slot_index),
    UNIQUE (tenant_id, id)
);

CREATE INDEX IF NOT EXISTS ix_gateway_sims_eligible
    ON gateway_sims (tenant_id, status, last_seen_at);

ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS sms_transport VARCHAR(16) NOT NULL DEFAULT 'SMPP';

ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS gateway_sim_id UUID;

ALTER TABLE gateway_sims
    ADD COLUMN IF NOT EXISTS iccid_fingerprint CHAR(64)
    CHECK (iccid_fingerprint IS NULL OR iccid_fingerprint ~ '^[0-9a-f]{64}$');

DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_number_pool_gateway_sim'
    ) THEN
        ALTER TABLE number_pool
            ADD CONSTRAINT fk_number_pool_gateway_sim
            FOREIGN KEY (gateway_sim_id) REFERENCES gateway_sims(id)
            ON DELETE RESTRICT NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_number_pool_sms_transport'
    ) THEN
        ALTER TABLE number_pool
            ADD CONSTRAINT ck_number_pool_sms_transport
            CHECK (
                (sms_transport = 'SMPP' AND gateway_sim_id IS NULL)
                OR
                (sms_transport = 'ANDROID' AND gateway_sim_id IS NOT NULL)
            ) NOT VALID;
    END IF;
END;
$migration$;

CREATE UNIQUE INDEX IF NOT EXISTS ux_number_pool_gateway_sim
    ON number_pool (gateway_sim_id)
    WHERE gateway_sim_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_number_pool_transport
    ON number_pool (tenant_id, sms_transport, status);

CREATE TABLE IF NOT EXISTS gateway_webhook_events (
    id BIGSERIAL PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    gateway_device_id UUID NOT NULL REFERENCES gateway_devices(id) ON DELETE CASCADE,
    provider_event_id VARCHAR(128) NOT NULL,
    event_type VARCHAR(48) NOT NULL,
    processing_status VARCHAR(16) NOT NULL DEFAULT 'RECEIVED'
        CHECK (processing_status IN ('RECEIVED', 'PROCESSING', 'PROCESSED', 'FAILED')),
    attempts SMALLINT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error_code VARCHAR(64),
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    processing_started_at TIMESTAMPTZ,
    processed_at TIMESTAMPTZ,
    UNIQUE (gateway_device_id, provider_event_id)
);

CREATE INDEX IF NOT EXISTS ix_gateway_webhook_events_stale
    ON gateway_webhook_events (processing_status, received_at)
    WHERE processing_status IN ('RECEIVED', 'PROCESSING', 'FAILED');

CREATE TABLE IF NOT EXISTS gateway_tenant_pricing (
    tenant_id UUID PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    sms_charge_micropln BIGINT NOT NULL DEFAULT 0 CHECK (sms_charge_micropln >= 0),
    voice_minute_charge_micropln BIGINT NOT NULL DEFAULT 0 CHECK (voice_minute_charge_micropln >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS gateway_cost_ledger (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
    gateway_device_id UUID,
    gateway_sim_id UUID,
    number_id UUID,
    message_id UUID,
    entry_type VARCHAR(24) NOT NULL
        CHECK (entry_type IN (
            'SIM_SUBSCRIPTION', 'SMS_USAGE', 'DEVICE_PURCHASE',
            'TOP_UP', 'USER_CHARGE', 'VOICE_USAGE', 'ADJUSTMENT'
        )),
    direction VARCHAR(8) NOT NULL CHECK (direction IN ('COST', 'CHARGE')),
    amount_micropln BIGINT NOT NULL CHECK (amount_micropln >= 0),
    quantity NUMERIC(14,3) NOT NULL DEFAULT 1 CHECK (quantity >= 0),
    unit VARCHAR(24) NOT NULL DEFAULT 'item',
    currency CHAR(3) NOT NULL DEFAULT 'PLN' CHECK (currency = 'PLN'),
    source VARCHAR(32) NOT NULL,
    external_reference VARCHAR(160) NOT NULL UNIQUE,
    description VARCHAR(240),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_gateway_cost_ledger_tenant_date
    ON gateway_cost_ledger (tenant_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS ix_gateway_cost_ledger_device_date
    ON gateway_cost_ledger (gateway_device_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS ix_gateway_cost_ledger_type_date
    ON gateway_cost_ledger (entry_type, occurred_at DESC);

CREATE OR REPLACE FUNCTION prevent_gateway_cost_ledger_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $function$
BEGIN
    RAISE EXCEPTION
        'gateway_cost_ledger is append-only; corrections must use an ADJUSTMENT entry'
        USING ERRCODE = '55000';
END;
$function$;

DROP TRIGGER IF EXISTS trg_gateway_cost_ledger_immutable ON gateway_cost_ledger;
CREATE TRIGGER trg_gateway_cost_ledger_immutable
BEFORE UPDATE OR DELETE ON gateway_cost_ledger
FOR EACH ROW
EXECUTE FUNCTION prevent_gateway_cost_ledger_mutation();

COMMENT ON TABLE gateway_cost_ledger IS
    'Append-only audit ledger in PLN micro-units. Correct entries with a new ADJUSTMENT, never mutate history.';

ALTER TABLE sms_messages
    ADD COLUMN IF NOT EXISTS gateway_event_id VARCHAR(128);

CREATE UNIQUE INDEX IF NOT EXISTS ux_sms_messages_gateway_event
    ON sms_messages (tenant_id, gateway_event_id)
    WHERE gateway_event_id IS NOT NULL;

ALTER TABLE sms_messages
    ADD COLUMN IF NOT EXISTS gateway_delivered_event_id VARCHAR(128);
ALTER TABLE sms_messages
    ADD COLUMN IF NOT EXISTS gateway_failed_event_id VARCHAR(128);
ALTER TABLE sms_messages
    ADD COLUMN IF NOT EXISTS gateway_cancelled_event_id VARCHAR(128);

CREATE UNIQUE INDEX IF NOT EXISTS ux_sms_messages_gateway_delivered_event
    ON sms_messages (tenant_id, gateway_delivered_event_id)
    WHERE gateway_delivered_event_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_sms_messages_gateway_failed_event
    ON sms_messages (tenant_id, gateway_failed_event_id)
    WHERE gateway_failed_event_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_sms_messages_gateway_cancelled_event
    ON sms_messages (tenant_id, gateway_cancelled_event_id)
    WHERE gateway_cancelled_event_id IS NOT NULL;

ALTER TABLE sms_parts_dlr
    ADD COLUMN IF NOT EXISTS gateway_event_id VARCHAR(128);

CREATE UNIQUE INDEX IF NOT EXISTS ux_sms_parts_gateway_event
    ON sms_parts_dlr (message_id, gateway_event_id)
    WHERE gateway_event_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS ux_gateway_devices_tenant_id
    ON gateway_devices (tenant_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_gateway_sims_tenant_id
    ON gateway_sims (tenant_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_number_pool_tenant_id
    ON number_pool (tenant_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_sms_messages_tenant_id
    ON sms_messages (tenant_id, id);

DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_gateway_sims_device_tenant'
    ) THEN
        ALTER TABLE gateway_sims
            ADD CONSTRAINT fk_gateway_sims_device_tenant
            FOREIGN KEY (tenant_id, gateway_device_id)
            REFERENCES gateway_devices (tenant_id, id)
            ON DELETE CASCADE NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_number_pool_gateway_sim_tenant'
    ) THEN
        ALTER TABLE number_pool
            ADD CONSTRAINT fk_number_pool_gateway_sim_tenant
            FOREIGN KEY (tenant_id, gateway_sim_id)
            REFERENCES gateway_sims (tenant_id, id)
            ON DELETE RESTRICT NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_gateway_webhook_events_device_tenant'
    ) THEN
        ALTER TABLE gateway_webhook_events
            ADD CONSTRAINT fk_gateway_webhook_events_device_tenant
            FOREIGN KEY (tenant_id, gateway_device_id)
            REFERENCES gateway_devices (tenant_id, id)
            ON DELETE CASCADE NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_gateway_cost_ledger_device_tenant'
    ) THEN
        ALTER TABLE gateway_cost_ledger
            ADD CONSTRAINT fk_gateway_cost_ledger_device_tenant
            FOREIGN KEY (tenant_id, gateway_device_id)
            REFERENCES gateway_devices (tenant_id, id)
            ON DELETE RESTRICT NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_gateway_cost_ledger_sim_tenant'
    ) THEN
        ALTER TABLE gateway_cost_ledger
            ADD CONSTRAINT fk_gateway_cost_ledger_sim_tenant
            FOREIGN KEY (tenant_id, gateway_sim_id)
            REFERENCES gateway_sims (tenant_id, id)
            ON DELETE RESTRICT NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_gateway_cost_ledger_number_tenant'
    ) THEN
        ALTER TABLE gateway_cost_ledger
            ADD CONSTRAINT fk_gateway_cost_ledger_number_tenant
            FOREIGN KEY (tenant_id, number_id)
            REFERENCES number_pool (tenant_id, id)
            ON DELETE RESTRICT NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_gateway_cost_ledger_message_tenant'
    ) THEN
        ALTER TABLE gateway_cost_ledger
            ADD CONSTRAINT fk_gateway_cost_ledger_message_tenant
            FOREIGN KEY (tenant_id, message_id)
            REFERENCES sms_messages (tenant_id, id)
            ON DELETE RESTRICT NOT VALID;
    END IF;
END;
$migration$;


-- Repair partially installed earlier versions of migration 0010.
-- Recover tenant ownership from the strongest available related row before
-- making it mandatory. Unresolvable historical records abort the migration.
UPDATE gateway_cost_ledger AS ledger
SET tenant_id = COALESCE(
    (SELECT message.tenant_id FROM sms_messages AS message WHERE message.id = ledger.message_id),
    (SELECT number.tenant_id FROM number_pool AS number WHERE number.id = ledger.number_id),
    (SELECT sim.tenant_id FROM gateway_sims AS sim WHERE sim.id = ledger.gateway_sim_id),
    (SELECT device.tenant_id FROM gateway_devices AS device WHERE device.id = ledger.gateway_device_id)
)
WHERE ledger.tenant_id IS NULL;

DO $repair$
BEGIN
    IF EXISTS (SELECT 1 FROM gateway_cost_ledger WHERE tenant_id IS NULL) THEN
        RAISE EXCEPTION
            'Android SIM migration cannot repair gateway_cost_ledger rows without tenant ownership';
    END IF;
END;
$repair$;

ALTER TABLE gateway_cost_ledger
    ALTER COLUMN tenant_id SET NOT NULL;

-- Older drafts used ON DELETE SET NULL single-column FKs. The immutable ledger
-- now uses tenant-scoped composite FKs with RESTRICT semantics.
ALTER TABLE gateway_cost_ledger
    DROP CONSTRAINT IF EXISTS gateway_cost_ledger_gateway_device_id_fkey;
ALTER TABLE gateway_cost_ledger
    DROP CONSTRAINT IF EXISTS gateway_cost_ledger_gateway_sim_id_fkey;
ALTER TABLE gateway_cost_ledger
    DROP CONSTRAINT IF EXISTS gateway_cost_ledger_number_id_fkey;
ALTER TABLE gateway_cost_ledger
    DROP CONSTRAINT IF EXISTS gateway_cost_ledger_message_id_fkey;

-- AI Control Plane: encrypted provider keys and tenant-scoped GGUF catalog.
CREATE TABLE IF NOT EXISTS ai_provider_credentials (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    provider_key VARCHAR(64) NOT NULL,
    display_name VARCHAR(96) NOT NULL,
    base_url TEXT NOT NULL,
    api_key_ciphertext BYTEA NOT NULL,
    key_fingerprint CHAR(64) NOT NULL,
    source_repository TEXT,
    capabilities JSONB NOT NULL DEFAULT '[]'::jsonb,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, provider_key, display_name)
);
CREATE INDEX IF NOT EXISTS ix_ai_provider_tenant_enabled
    ON ai_provider_credentials (tenant_id, enabled);

CREATE TABLE IF NOT EXISTS ai_model_catalog (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    provider_id UUID REFERENCES ai_provider_credentials(id) ON DELETE SET NULL,
    model_id VARCHAR(256) NOT NULL,
    repo_id VARCHAR(193) NOT NULL,
    filename VARCHAR(512) NOT NULL,
    revision VARCHAR(128) NOT NULL DEFAULT 'main',
    format VARCHAR(16) NOT NULL DEFAULT 'GGUF',
    tasks JSONB NOT NULL DEFAULT '["general"]'::jsonb,
    priority INTEGER NOT NULL DEFAULT 100,
    expected_sha256 CHAR(64),
    actual_sha256 CHAR(64),
    size_bytes BIGINT,
    status VARCHAR(16) NOT NULL DEFAULT 'CATALOG',
    local_path TEXT,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ai_model_format_check CHECK (format = 'GGUF'),
    CONSTRAINT ai_model_status_check CHECK (status IN ('CATALOG', 'DOWNLOADING', 'READY', 'FAILED')),
    CONSTRAINT ai_model_sha256_check CHECK (expected_sha256 IS NULL OR expected_sha256 ~ '^[0-9a-f]{64}$'),
    UNIQUE (tenant_id, repo_id, revision, filename)
);
CREATE INDEX IF NOT EXISTS ix_ai_model_route
    ON ai_model_catalog (tenant_id, status, format, priority DESC);

