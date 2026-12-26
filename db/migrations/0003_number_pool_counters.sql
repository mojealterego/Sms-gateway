-- Migration 0003: atomic daily SMS segment capacity reservations.
-- Apply after a verified backup:
--   docker compose exec -T postgres sh -lc 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/migrations/0003_number_pool_counters.sql
-- Safe to re-run. Counters are reconstructed from today's persisted SMS attempts.

BEGIN;

ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS daily_sms_sent INT NOT NULL DEFAULT 0
        CHECK (daily_sms_sent >= 0);

ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS last_reset_date DATE NOT NULL DEFAULT CURRENT_DATE;

-- Backfill this calendar day's usage as transmitted/requested segments, not
-- message rows. Existing API attempts are persisted in sms_messages and are
-- the source of truth for the migration.
UPDATE number_pool AS n
SET daily_sms_sent = COALESCE((
        SELECT SUM(m.parts_count)::integer
        FROM sms_messages AS m
        WHERE m.number_id = n.id
          AND m.direction = 'MT'
          AND m.created_at >= date_trunc('day', now())
    ), 0),
    last_reset_date = CURRENT_DATE;

COMMIT;
