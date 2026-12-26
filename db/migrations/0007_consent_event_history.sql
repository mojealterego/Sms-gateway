-- 0007: append-only consent grant/withdrawal history.
-- Apply after 0006_consent_withdrawal_evidence.sql. Safe to re-run.
BEGIN;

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
AS $
BEGIN
    RAISE EXCEPTION 'consent_events is append-only';
END;
$;

DROP TRIGGER IF EXISTS trg_consent_events_append_only ON consent_events;
CREATE TRIGGER trg_consent_events_append_only
BEFORE UPDATE OR DELETE ON consent_events
FOR EACH ROW
EXECUTE FUNCTION prevent_consent_event_mutation();

COMMIT;
