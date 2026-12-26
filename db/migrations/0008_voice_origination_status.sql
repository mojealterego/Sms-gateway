-- 0008: track voice origination outcome independently from call termination.
-- Existing CDR rows were written only after an originate command was accepted.
-- Apply after 0007_consent_event_history.sql. Safe to re-run.
BEGIN;

ALTER TABLE voice_cdrs
    ADD COLUMN IF NOT EXISTS origination_status VARCHAR(16) NOT NULL DEFAULT 'ACCEPTED'
        CHECK (origination_status IN ('ORIGINATING', 'ACCEPTED', 'FAILED', 'UNKNOWN'));

CREATE INDEX IF NOT EXISTS ix_cdr_origination_status
    ON voice_cdrs (tenant_id, origination_status, started_at DESC)
    WHERE origination_status IN ('ORIGINATING', 'UNKNOWN');

COMMIT;
