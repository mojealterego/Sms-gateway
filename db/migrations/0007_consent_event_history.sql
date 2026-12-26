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

-- Preserve the latest grant evidence already present on existing rows.
INSERT INTO consent_events(
    tenant_id, recipient_e164, purpose, event_type, legal_basis,
    source, evidence_reference, occurred_at
)
SELECT
    c.tenant_id, c.recipient_e164, c.purpose, 'GRANTED', c.legal_basis,
    c.source, c.evidence_reference, c.granted_at
FROM consent_registry c
WHERE NOT EXISTS (
    SELECT 1
    FROM consent_events e
    WHERE e.tenant_id = c.tenant_id
      AND e.recipient_e164 = c.recipient_e164
      AND e.purpose = c.purpose
      AND e.event_type = 'GRANTED'
      AND e.occurred_at = c.granted_at
      AND e.legal_basis IS NOT DISTINCT FROM c.legal_basis
      AND e.source = c.source
      AND e.evidence_reference IS NOT DISTINCT FROM c.evidence_reference
);

-- Also preserve the most recent withdrawal state when it exists.
INSERT INTO consent_events(
    tenant_id, recipient_e164, purpose, event_type, legal_basis,
    source, evidence_reference, occurred_at
)
SELECT
    c.tenant_id,
    c.recipient_e164,
    c.purpose,
    'WITHDRAWN',
    c.legal_basis,
    COALESCE(c.withdrawn_source, 'LEGACY_BACKFILL'),
    c.withdrawal_evidence_reference,
    COALESCE(c.withdrawn_at, now())
FROM consent_registry c
WHERE c.status = 'WITHDRAWN'
  AND NOT EXISTS (
      SELECT 1
      FROM consent_events e
      WHERE e.tenant_id = c.tenant_id
        AND e.recipient_e164 = c.recipient_e164
        AND e.purpose = c.purpose
        AND e.event_type = 'WITHDRAWN'
        AND e.occurred_at = COALESCE(c.withdrawn_at, now())
        AND e.source = COALESCE(c.withdrawn_source, 'LEGACY_BACKFILL')
        AND e.evidence_reference IS NOT DISTINCT FROM c.withdrawal_evidence_reference
  );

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

COMMIT;
