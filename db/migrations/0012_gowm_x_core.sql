-- GOWM-X core: explicit SIP policies and auditable telemetry.
-- No spoofing authority is granted by this schema; verified ownership remains mandatory.

CREATE TABLE IF NOT EXISTS sip_routing_policies (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    name VARCHAR(96) NOT NULL,
    priority INTEGER NOT NULL DEFAULT 100,
    codec_preference JSONB NOT NULL DEFAULT '["opus", "PCMA", "PCMU"]'::jsonb,
    rewrite_rules JSONB NOT NULL DEFAULT '{}'::jsonb,
    failover_endpoint TEXT,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, name)
);

CREATE TABLE IF NOT EXISTS telemetry_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID REFERENCES tenants(id) ON DELETE SET NULL,
    event_kind VARCHAR(96) NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_telemetry_events_kind_time
    ON telemetry_events (event_kind, occurred_at DESC);
