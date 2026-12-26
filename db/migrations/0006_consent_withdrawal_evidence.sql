-- 0006: preserve withdrawal provenance for consent records.
-- Apply after 0005_sms_outbound_outbox.sql. Safe to re-run.
BEGIN;

ALTER TABLE consent_registry
    ADD COLUMN IF NOT EXISTS withdrawn_source VARCHAR(80);

ALTER TABLE consent_registry
    ADD COLUMN IF NOT EXISTS withdrawal_evidence_reference VARCHAR(256);

COMMIT;
