-- Migration 0002: align the existing database with the hardened init schema.
-- Safe to re-run. Apply with:
--   docker compose exec -T postgres sh -lc 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/migrations/0002_schema_hardening.sql
-- Take and verify a database backup before applying to production.

BEGIN;

ALTER TABLE sms_parts_dlr
    ADD COLUMN IF NOT EXISTS jasmin_msg_id VARCHAR(128);
ALTER TABLE sms_parts_dlr
    ADD COLUMN IF NOT EXISTS raw_dlr_payload TEXT;

CREATE INDEX IF NOT EXISTS ix_number_pool_eligible
    ON number_pool (tenant_id, last_assigned_at NULLS FIRST, created_at)
    WHERE status = 'ACTIVE' AND verified_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_sticky_expiry
    ON sticky_sender_routes (expires_at)
    WHERE expires_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_consent_active_lookup
    ON consent_registry (tenant_id, recipient_e164, purpose)
    WHERE status = 'ACTIVE';

CREATE INDEX IF NOT EXISTS ix_sms_remote_thread
    ON sms_messages (tenant_id, remote_e164, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_sms_number_day
    ON sms_messages (number_id, created_at);

CREATE INDEX IF NOT EXISTS ix_dlr_jasmin_id
    ON sms_parts_dlr (jasmin_msg_id)
    WHERE jasmin_msg_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_dlr_state_time
    ON sms_parts_dlr (dlr_state, submitted_at);

CREATE INDEX IF NOT EXISTS ix_idempotency_created
    ON api_idempotency (created_at);

CREATE INDEX IF NOT EXISTS ix_webhook_pending_due
    ON webhook_outbox (next_attempt_at, created_at)
    WHERE delivered_at IS NULL;

-- Align the tenant used by the committed .env.example. Existing tenant rows
-- and all their data remain untouched.
INSERT INTO tenants (id, name)
VALUES ('11111111-1111-1111-1111-111111111111', 'SMS gateway development tenant')
ON CONFLICT (id) DO NOTHING;

COMMIT;
