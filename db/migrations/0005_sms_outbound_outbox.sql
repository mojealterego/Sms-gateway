-- 0005: asynchronous SMS submission outbox.
-- Safe to apply after 0004_native_jasmin_dlr.sql.
BEGIN;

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

COMMIT;
