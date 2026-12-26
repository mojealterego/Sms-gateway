-- Short-lived SIP Digest credentials for Kamailio WSS registration.
-- The backend stores only HA1/HA1b; plaintext SIP passwords are never persisted.

CREATE TABLE IF NOT EXISTS sip_agent_credentials (
    username VARCHAR(64) NOT NULL,
    domain VARCHAR(253) NOT NULL,
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    ha1 CHAR(32) NOT NULL CHECK (ha1 ~ '^[0-9a-f]{32}$'),
    ha1b CHAR(32) NOT NULL CHECK (ha1b ~ '^[0-9a-f]{32}$'),
    expires_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (username, domain)
);

CREATE INDEX IF NOT EXISTS ix_sip_agent_credentials_expiry
    ON sip_agent_credentials (expires_at);

CREATE OR REPLACE VIEW sip_subscriber_active
WITH (security_barrier = true)
AS
SELECT
    username,
    domain,
    ''::VARCHAR(64) AS password,
    ha1,
    ha1b
FROM sip_agent_credentials
WHERE expires_at > now();

COMMENT ON TABLE sip_agent_credentials IS
    'Short-lived SIP Digest HA1 credentials issued by the API; no plaintext SIP password is stored.';
COMMENT ON VIEW sip_subscriber_active IS
    'Kamailio auth_db read-only view exposing only non-expired SIP Digest credentials.';

