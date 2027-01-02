-- Tenant-scoped AI provider credentials, GGUF catalog and routing metadata.
-- API keys are encrypted by the application before insertion; this schema never
-- stores a plaintext key or exposes ciphertext through the API.

CREATE TABLE IF NOT EXISTS ai_provider_credentials (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    provider_key VARCHAR(64) NOT NULL,
    display_name VARCHAR(96) NOT NULL,
    base_url TEXT NOT NULL,
    api_key_ciphertext BYTEA NOT NULL,
    key_fingerprint CHAR(64) NOT NULL,
    source_repository TEXT,
    capabilities JSONB NOT NULL DEFAULT '[]'::jsonb,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, provider_key, display_name)
);

CREATE INDEX IF NOT EXISTS ix_ai_provider_tenant_enabled
    ON ai_provider_credentials (tenant_id, enabled);

CREATE TABLE IF NOT EXISTS ai_model_catalog (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    provider_id UUID REFERENCES ai_provider_credentials(id) ON DELETE SET NULL,
    model_id VARCHAR(256) NOT NULL,
    repo_id VARCHAR(193) NOT NULL,
    filename VARCHAR(512) NOT NULL,
    revision VARCHAR(128) NOT NULL DEFAULT 'main',
    format VARCHAR(16) NOT NULL DEFAULT 'GGUF',
    tasks JSONB NOT NULL DEFAULT '["general"]'::jsonb,
    priority INTEGER NOT NULL DEFAULT 100,
    expected_sha256 CHAR(64),
    actual_sha256 CHAR(64),
    size_bytes BIGINT,
    status VARCHAR(16) NOT NULL DEFAULT 'CATALOG',
    local_path TEXT,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ai_model_format_check CHECK (format = 'GGUF'),
    CONSTRAINT ai_model_status_check CHECK (status IN ('CATALOG', 'DOWNLOADING', 'READY', 'FAILED')),
    CONSTRAINT ai_model_sha256_check CHECK (expected_sha256 IS NULL OR expected_sha256 ~ '^[0-9a-f]{64}$'),
    UNIQUE (tenant_id, repo_id, revision, filename)
);

CREATE INDEX IF NOT EXISTS ix_ai_model_route
    ON ai_model_catalog (tenant_id, status, format, priority DESC);
