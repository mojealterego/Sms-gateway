-- GOWM-X virtual phone domain: legal DID leasing, callback proxy state and reverse e-mail aliases.
-- Apply after a verified PostgreSQL backup:
--   psql -v ON_ERROR_STOP=1 ... < db/migrations/0011_virtual_phone.sql

CREATE TABLE IF NOT EXISTS dno_numbers (
    e164_number VARCHAR(16) PRIMARY KEY,
    source VARCHAR(128) NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (e164_number ~ '^\+[1-9][0-9]{7,14}$')
);

CREATE TABLE IF NOT EXISTS virtual_numbers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    e164_number VARCHAR(16),
    alias_pattern VARCHAR(64) NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'CANDIDATE_UNVERIFIED',
    tier VARCHAR(16) NOT NULL DEFAULT 'FREE',
    vanity_score SMALLINT NOT NULL DEFAULT 0 CHECK (vanity_score BETWEEN 0 AND 100),
    target_uri TEXT,
    capabilities JSONB NOT NULL DEFAULT '{}'::jsonb,
    verified_at TIMESTAMPTZ,
    verification_reference VARCHAR(128),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, alias_pattern),
    UNIQUE (tenant_id, e164_number),
    CHECK (e164_number IS NULL OR e164_number ~ '^\+[1-9][0-9]{7,14}$'),
    CHECK (status IN ('CANDIDATE_UNVERIFIED', 'ACTIVE', 'QUARANTINE', 'DISABLED')),
    CHECK (tier IN ('FREE', 'GOLD', 'PLATINUM'))
);

CREATE INDEX IF NOT EXISTS ix_virtual_numbers_lookup
    ON virtual_numbers (tenant_id, e164_number, status);

CREATE TABLE IF NOT EXISTS virtual_proxy_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    caller_uri TEXT NOT NULL,
    callee_e164 VARCHAR(16) NOT NULL,
    virtual_proxy_did VARCHAR(16) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (status IN ('ACTIVE', 'EXPIRED', 'DISCONNECTED')),
    CHECK (callee_e164 ~ '^\+[1-9][0-9]{7,14}$'),
    CHECK (virtual_proxy_did ~ '^\+[1-9][0-9]{7,14}$')
);

CREATE INDEX IF NOT EXISTS ix_virtual_proxy_callback
    ON virtual_proxy_sessions (tenant_id, virtual_proxy_did, status, expires_at);

CREATE TABLE IF NOT EXISTS reverse_email_aliases (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    owner_alias VARCHAR(320) NOT NULL,
    contact_email VARCHAR(320) NOT NULL,
    reverse_alias VARCHAR(320) NOT NULL UNIQUE,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, owner_alias, contact_email)
);

CREATE TABLE IF NOT EXISTS virtual_call_session_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    call_id VARCHAR(255) NOT NULL UNIQUE,
    caller VARCHAR(320) NOT NULL,
    callee_alias VARCHAR(320) NOT NULL,
    state VARCHAR(32) NOT NULL,
    duration_seconds INTEGER NOT NULL DEFAULT 0 CHECK (duration_seconds >= 0),
    rtp_stats JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (state IN ('IDLE', 'DIALING', 'RINGING', 'ACTIVE', 'DISCONNECTED'))
);

CREATE INDEX IF NOT EXISTS ix_virtual_call_logs_tenant_time
    ON virtual_call_session_logs (tenant_id, created_at DESC);
