-- Migration 0004: native Jasmin DLR correlation.
-- Apply after a verified database backup. Safe to re-run.
BEGIN;

-- Jasmin assigns its own ID at submission time. The SMSC ID arrives later
-- in the native DLR callback (id_smsc), so it must be nullable beforehand.
ALTER TABLE sms_parts_dlr
    ALTER COLUMN smsc_msg_id DROP NOT NULL;

CREATE INDEX IF NOT EXISTS ix_dlr_native_correlation
    ON sms_parts_dlr (carrier_id, jasmin_msg_id)
    WHERE jasmin_msg_id IS NOT NULL;

COMMIT;
