-- Android SIM Gateway: device registry, SIM inventory, webhook deduplication
-- and append-only cost/billing ledger. Existing SMPP numbers default to SMPP.

CREATE TABLE IF NOT EXISTS gateway_devices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    display_name VARCHAR(80) NOT NULL,
    api_mode VARCHAR(12) NOT NULL CHECK (api_mode IN ('LOCAL','PRIVATE')),
    api_base_url TEXT NOT NULL,
    auth_username VARCHAR(128) NOT NULL,
    auth_password_ciphertext BYTEA NOT NULL,
    webhook_signing_key_ciphertext BYTEA NOT NULL,
    provider_device_id VARCHAR(96),
    status VARCHAR(16) NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING','ONLINE','OFFLINE','QUARANTINE','DISABLED')),
    last_seen_at TIMESTAMPTZ,
    last_health_check_at TIMESTAMPTZ,
    last_health_ok_at TIMESTAMPTZ,
    last_error_code VARCHAR(64),
    registered_webhooks JSONB NOT NULL DEFAULT '[]'::jsonb
        CHECK (jsonb_typeof(registered_webhooks) = 'array'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_gateway_device_provider_id
    ON gateway_devices (tenant_id, provider_device_id)
    WHERE provider_device_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_gateway_devices_health
    ON gateway_devices (status, last_health_check_at);

CREATE TABLE IF NOT EXISTS gateway_sims (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    gateway_device_id UUID NOT NULL REFERENCES gateway_devices(id) ON DELETE CASCADE,
    sim_number SMALLINT NOT NULL CHECK (sim_number BETWEEN 1 AND 3),
    slot_index SMALLINT NOT NULL CHECK (slot_index BETWEEN 0 AND 2),
    phone_number VARCHAR(16)
        CHECK (phone_number IS NULL OR phone_number ~ '^\+48[1-9][0-9]{8}$'),
    carrier_name VARCHAR(80),
    iccid_last4 CHAR(4),
    iccid_fingerprint CHAR(64)
        CHECK (iccid_fingerprint IS NULL OR iccid_fingerprint ~ '^[0-9a-f]{64}        CHECK (status IN ('ACTIVE','OFFLINE','QUARANTINE','DISABLED')),
    daily_sms_cap INT NOT NULL DEFAULT 2000 CHECK (daily_sms_cap BETWEEN 1 AND 500000),
    daily_sms_sent INT NOT NULL DEFAULT 0 CHECK (daily_sms_sent >= 0),
    last_reset_date DATE NOT NULL DEFAULT CURRENT_DATE,
    monthly_cost_micropln BIGINT NOT NULL DEFAULT 0 CHECK (monthly_cost_micropln >= 0),
    sms_cost_micropln BIGINT NOT NULL DEFAULT 0 CHECK (sms_cost_micropln >= 0),
    last_seen_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (gateway_device_id, sim_number),
    UNIQUE (gateway_device_id, slot_index),
    UNIQUE (tenant_id, id)
);

CREATE INDEX IF NOT EXISTS ix_gateway_sims_eligible
    ON gateway_sims (tenant_id, status, last_seen_at);

ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS sms_transport VARCHAR(16) NOT NULL DEFAULT 'SMPP';
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS gateway_sim_id UUID;

DO $
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_number_pool_gateway_sim'
    ) THEN
        ALTER TABLE number_pool
            ADD CONSTRAINT fk_number_pool_gateway_sim
            FOREIGN KEY (gateway_sim_id) REFERENCES gateway_sims(id) ON DELETE RESTRICT
            NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_number_pool_sms_transport'
    ) THEN
        ALTER TABLE number_pool
            ADD CONSTRAINT ck_number_pool_sms_transport
            CHECK (
                (sms_transport = 'SMPP' AND gateway_sim_id IS NULL)
                OR
                (sms_transport = 'ANDROID' AND gateway_sim_id IS NOT NULL)
            ) NOT VALID;
    END IF;
END;
$;

CREATE UNIQUE INDEX IF NOT EXISTS ux_number_pool_gateway_sim
    ON number_pool (gateway_sim_id)
    WHERE gateway_sim_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_number_pool_transport
    ON number_pool (tenant_id, sms_transport, status);

CREATE TABLE IF NOT EXISTS gateway_webhook_events (
    id BIGSERIAL PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    gateway_device_id UUID NOT NULL REFERENCES gateway_devices(id) ON DELETE CASCADE,
    provider_event_id VARCHAR(128) NOT NULL,
    event_type VARCHAR(48) NOT NULL,
    processing_status VARCHAR(16) NOT NULL DEFAULT 'RECEIVED'
        CHECK (processing_status IN ('RECEIVED','PROCESSING','PROCESSED','FAILED')),
    attempts SMALLINT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error_code VARCHAR(64),
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    processing_started_at TIMESTAMPTZ,
    processed_at TIMESTAMPTZ,
    UNIQUE (gateway_device_id, provider_event_id)
);

CREATE INDEX IF NOT EXISTS ix_gateway_webhook_events_stale
    ON gateway_webhook_events (processing_status, received_at)
    WHERE processing_status IN ('RECEIVED','PROCESSING','FAILED');

CREATE TABLE IF NOT EXISTS gateway_tenant_pricing (
    tenant_id UUID PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    sms_charge_micropln BIGINT NOT NULL DEFAULT 0 CHECK (sms_charge_micropln >= 0),
    voice_minute_charge_micropln BIGINT NOT NULL DEFAULT 0 CHECK (voice_minute_charge_micropln >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS gateway_cost_ledger (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID REFERENCES tenants(id) ON DELETE RESTRICT,
    gateway_device_id UUID REFERENCES gateway_devices(id) ON DELETE RESTRICT,
    gateway_sim_id UUID REFERENCES gateway_sims(id) ON DELETE RESTRICT,
    number_id UUID REFERENCES number_pool(id) ON DELETE RESTRICT,
    message_id UUID REFERENCES sms_messages(id) ON DELETE RESTRICT,
    entry_type VARCHAR(24) NOT NULL
        CHECK (entry_type IN (
            'SIM_SUBSCRIPTION','SMS_USAGE','DEVICE_PURCHASE',
            'TOP_UP','USER_CHARGE','VOICE_USAGE','ADJUSTMENT'
        )),
    direction VARCHAR(8) NOT NULL CHECK (direction IN ('COST','CHARGE')),
    amount_micropln BIGINT NOT NULL CHECK (amount_micropln >= 0),
    quantity NUMERIC(14,3) NOT NULL DEFAULT 1 CHECK (quantity >= 0),
    unit VARCHAR(24) NOT NULL DEFAULT 'item',
    currency CHAR(3) NOT NULL DEFAULT 'PLN' CHECK (currency = 'PLN'),
    source VARCHAR(32) NOT NULL,
    external_reference VARCHAR(160) NOT NULL UNIQUE,
    description VARCHAR(240),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_gateway_cost_ledger_tenant_date
    ON gateway_cost_ledger (tenant_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS ix_gateway_cost_ledger_device_date
    ON gateway_cost_ledger (gateway_device_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS ix_gateway_cost_ledger_type_date
    ON gateway_cost_ledger (entry_type, occurred_at DESC);



-- Cost and charge records are immutable audit entries.
CREATE OR REPLACE FUNCTION prevent_gateway_cost_ledger_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'gateway_cost_ledger is append-only; corrections must use an ADJUSTMENT entry'
        USING ERRCODE = '55000';
END;
$$;

DROP TRIGGER IF EXISTS trg_gateway_cost_ledger_immutable ON gateway_cost_ledger;
CREATE TRIGGER trg_gateway_cost_ledger_immutable
BEFORE UPDATE OR DELETE ON gateway_cost_ledger
FOR EACH ROW
EXECUTE FUNCTION prevent_gateway_cost_ledger_mutation();

COMMENT ON TABLE gateway_cost_ledger IS
    'Append-only audit ledger in PLN micro-units. Correct entries with a new ADJUSTMENT, never mutate history.';



-- Idempotency at the business-row layer protects against a crash after a
-- webhook side effect commits but before its event row reaches PROCESSED.
ALTER TABLE sms_messages
    ADD COLUMN IF NOT EXISTS gateway_event_id VARCHAR(128);

CREATE UNIQUE INDEX IF NOT EXISTS ux_sms_messages_gateway_event
    ON sms_messages (tenant_id, gateway_event_id)
    WHERE gateway_event_id IS NOT NULL;

ALTER TABLE sms_parts_dlr
    ADD COLUMN IF NOT EXISTS gateway_event_id VARCHAR(128);

CREATE UNIQUE INDEX IF NOT EXISTS ux_sms_parts_gateway_event
    ON sms_parts_dlr (gateway_event_id)
    WHERE gateway_event_id IS NOT NULL;

),
    status VARCHAR(16) NOT NULL DEFAULT 'OFFLINE'
        CHECK (status IN ('ACTIVE','OFFLINE','QUARANTINE','DISABLED')),
    daily_sms_cap INT NOT NULL DEFAULT 2000 CHECK (daily_sms_cap BETWEEN 1 AND 500000),
    daily_sms_sent INT NOT NULL DEFAULT 0 CHECK (daily_sms_sent >= 0),
    last_reset_date DATE NOT NULL DEFAULT CURRENT_DATE,
    monthly_cost_micropln BIGINT NOT NULL DEFAULT 0 CHECK (monthly_cost_micropln >= 0),
    sms_cost_micropln BIGINT NOT NULL DEFAULT 0 CHECK (sms_cost_micropln >= 0),
    last_seen_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (gateway_device_id, sim_number),
    UNIQUE (gateway_device_id, slot_index),
    UNIQUE (tenant_id, id)
);

CREATE INDEX IF NOT EXISTS ix_gateway_sims_eligible
    ON gateway_sims (tenant_id, status, last_seen_at);

ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS sms_transport VARCHAR(16) NOT NULL DEFAULT 'SMPP';
ALTER TABLE number_pool
    ADD COLUMN IF NOT EXISTS gateway_sim_id UUID;

DO $
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_number_pool_gateway_sim'
    ) THEN
        ALTER TABLE number_pool
            ADD CONSTRAINT fk_number_pool_gateway_sim
            FOREIGN KEY (gateway_sim_id) REFERENCES gateway_sims(id) ON DELETE RESTRICT
            NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_number_pool_sms_transport'
    ) THEN
        ALTER TABLE number_pool
            ADD CONSTRAINT ck_number_pool_sms_transport
            CHECK (
                (sms_transport = 'SMPP' AND gateway_sim_id IS NULL)
                OR
                (sms_transport = 'ANDROID' AND gateway_sim_id IS NOT NULL)
            ) NOT VALID;
    END IF;
END;
$;

CREATE UNIQUE INDEX IF NOT EXISTS ux_number_pool_gateway_sim
    ON number_pool (gateway_sim_id)
    WHERE gateway_sim_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_number_pool_transport
    ON number_pool (tenant_id, sms_transport, status);

CREATE TABLE IF NOT EXISTS gateway_webhook_events (
    id BIGSERIAL PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    gateway_device_id UUID NOT NULL REFERENCES gateway_devices(id) ON DELETE CASCADE,
    provider_event_id VARCHAR(128) NOT NULL,
    event_type VARCHAR(48) NOT NULL,
    processing_status VARCHAR(16) NOT NULL DEFAULT 'RECEIVED'
        CHECK (processing_status IN ('RECEIVED','PROCESSING','PROCESSED','FAILED')),
    attempts SMALLINT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error_code VARCHAR(64),
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    processing_started_at TIMESTAMPTZ,
    processed_at TIMESTAMPTZ,
    UNIQUE (gateway_device_id, provider_event_id)
);

CREATE INDEX IF NOT EXISTS ix_gateway_webhook_events_stale
    ON gateway_webhook_events (processing_status, received_at)
    WHERE processing_status IN ('RECEIVED','PROCESSING','FAILED');

CREATE TABLE IF NOT EXISTS gateway_tenant_pricing (
    tenant_id UUID PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    sms_charge_micropln BIGINT NOT NULL DEFAULT 0 CHECK (sms_charge_micropln >= 0),
    voice_minute_charge_micropln BIGINT NOT NULL DEFAULT 0 CHECK (voice_minute_charge_micropln >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS gateway_cost_ledger (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID REFERENCES tenants(id) ON DELETE RESTRICT,
    gateway_device_id UUID REFERENCES gateway_devices(id) ON DELETE RESTRICT,
    gateway_sim_id UUID REFERENCES gateway_sims(id) ON DELETE RESTRICT,
    number_id UUID REFERENCES number_pool(id) ON DELETE RESTRICT,
    message_id UUID REFERENCES sms_messages(id) ON DELETE RESTRICT,
    entry_type VARCHAR(24) NOT NULL
        CHECK (entry_type IN (
            'SIM_SUBSCRIPTION','SMS_USAGE','DEVICE_PURCHASE',
            'TOP_UP','USER_CHARGE','VOICE_USAGE','ADJUSTMENT'
        )),
    direction VARCHAR(8) NOT NULL CHECK (direction IN ('COST','CHARGE')),
    amount_micropln BIGINT NOT NULL CHECK (amount_micropln >= 0),
    quantity NUMERIC(14,3) NOT NULL DEFAULT 1 CHECK (quantity >= 0),
    unit VARCHAR(24) NOT NULL DEFAULT 'item',
    currency CHAR(3) NOT NULL DEFAULT 'PLN' CHECK (currency = 'PLN'),
    source VARCHAR(32) NOT NULL,
    external_reference VARCHAR(160) NOT NULL UNIQUE,
    description VARCHAR(240),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_gateway_cost_ledger_tenant_date
    ON gateway_cost_ledger (tenant_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS ix_gateway_cost_ledger_device_date
    ON gateway_cost_ledger (gateway_device_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS ix_gateway_cost_ledger_type_date
    ON gateway_cost_ledger (entry_type, occurred_at DESC);



-- Cost and charge records are immutable audit entries.
CREATE OR REPLACE FUNCTION prevent_gateway_cost_ledger_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'gateway_cost_ledger is append-only; corrections must use an ADJUSTMENT entry'
        USING ERRCODE = '55000';
END;
$$;

DROP TRIGGER IF EXISTS trg_gateway_cost_ledger_immutable ON gateway_cost_ledger;
CREATE TRIGGER trg_gateway_cost_ledger_immutable
BEFORE UPDATE OR DELETE ON gateway_cost_ledger
FOR EACH ROW
EXECUTE FUNCTION prevent_gateway_cost_ledger_mutation();

COMMENT ON TABLE gateway_cost_ledger IS
    'Append-only audit ledger in PLN micro-units. Correct entries with a new ADJUSTMENT, never mutate history.';



-- Idempotency at the business-row layer protects against a crash after a
-- webhook side effect commits but before its event row reaches PROCESSED.
ALTER TABLE sms_messages
    ADD COLUMN IF NOT EXISTS gateway_event_id VARCHAR(128);

CREATE UNIQUE INDEX IF NOT EXISTS ux_sms_messages_gateway_event
    ON sms_messages (tenant_id, gateway_event_id)
    WHERE gateway_event_id IS NOT NULL;

ALTER TABLE sms_parts_dlr
    ADD COLUMN IF NOT EXISTS gateway_event_id VARCHAR(128);

CREATE UNIQUE INDEX IF NOT EXISTS ux_sms_parts_gateway_event
    ON sms_parts_dlr (gateway_event_id)
    WHERE gateway_event_id IS NOT NULL;



ALTER TABLE gateway_sims
    ADD COLUMN IF NOT EXISTS iccid_fingerprint CHAR(64)
    CHECK (iccid_fingerprint IS NULL OR iccid_fingerprint ~ '^[0-9a-f]{64}$');

CREATE UNIQUE INDEX IF NOT EXISTS ux_gateway_devices_tenant_id
    ON gateway_devices (tenant_id,id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_gateway_sims_tenant_id
    ON gateway_sims (tenant_id,id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_number_pool_tenant_id
    ON number_pool (tenant_id,id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_sms_messages_tenant_id
    ON sms_messages (tenant_id,id);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname='fk_gateway_sims_device_tenant'
    ) THEN
        ALTER TABLE gateway_sims
            ADD CONSTRAINT fk_gateway_sims_device_tenant
            FOREIGN KEY (tenant_id,gateway_device_id)
            REFERENCES gateway_devices (tenant_id,id)
            ON DELETE CASCADE NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname='fk_number_pool_gateway_sim_tenant'
    ) THEN
        ALTER TABLE number_pool
            ADD CONSTRAINT fk_number_pool_gateway_sim_tenant
            FOREIGN KEY (tenant_id,gateway_sim_id)
            REFERENCES gateway_sims (tenant_id,id)
            ON DELETE RESTRICT NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname='fk_gateway_webhook_events_device_tenant'
    ) THEN
        ALTER TABLE gateway_webhook_events
            ADD CONSTRAINT fk_gateway_webhook_events_device_tenant
            FOREIGN KEY (tenant_id,gateway_device_id)
            REFERENCES gateway_devices (tenant_id,id)
            ON DELETE CASCADE NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname='fk_gateway_cost_ledger_device_tenant'
    ) THEN
        ALTER TABLE gateway_cost_ledger
            ADD CONSTRAINT fk_gateway_cost_ledger_device_tenant
            FOREIGN KEY (tenant_id,gateway_device_id)
            REFERENCES gateway_devices (tenant_id,id)
            ON DELETE RESTRICT NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname='fk_gateway_cost_ledger_sim_tenant'
    ) THEN
        ALTER TABLE gateway_cost_ledger
            ADD CONSTRAINT fk_gateway_cost_ledger_sim_tenant
            FOREIGN KEY (tenant_id,gateway_sim_id)
            REFERENCES gateway_sims (tenant_id,id)
            ON DELETE RESTRICT NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname='fk_gateway_cost_ledger_number_tenant'
    ) THEN
        ALTER TABLE gateway_cost_ledger
            ADD CONSTRAINT fk_gateway_cost_ledger_number_tenant
            FOREIGN KEY (tenant_id,number_id)
            REFERENCES number_pool (tenant_id,id)
            ON DELETE RESTRICT NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname='fk_gateway_cost_ledger_message_tenant'
    ) THEN
        ALTER TABLE gateway_cost_ledger
            ADD CONSTRAINT fk_gateway_cost_ledger_message_tenant
            FOREIGN KEY (tenant_id,message_id)
            REFERENCES sms_messages (tenant_id,id)
            ON DELETE RESTRICT NOT VALID;
    END IF;
END;
$$;

