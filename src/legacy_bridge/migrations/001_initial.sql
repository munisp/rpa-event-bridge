CREATE TABLE IF NOT EXISTS bridge_claims (
    route_name TEXT NOT NULL,
    event_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('processing', 'retry', 'completed', 'dead_letter')),
    attempts INTEGER NOT NULL,
    lease_owner TEXT,
    lease_until TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ,
    PRIMARY KEY (route_name, event_id)
);

CREATE INDEX IF NOT EXISTS bridge_claims_retry_idx
    ON bridge_claims (status, lease_until);

CREATE TABLE IF NOT EXISTS bridge_mappings (
    route_name TEXT NOT NULL,
    source_system TEXT NOT NULL,
    target_system TEXT NOT NULL,
    source_record_id TEXT NOT NULL,
    target_record_id TEXT NOT NULL,
    last_source_version TEXT NOT NULL,
    last_fingerprint TEXT NOT NULL,
    last_correlation_id TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (route_name, source_record_id)
);

CREATE INDEX IF NOT EXISTS bridge_mappings_reverse_idx
    ON bridge_mappings (target_system, target_record_id);

CREATE TABLE IF NOT EXISTS bridge_snapshots (
    system TEXT NOT NULL,
    record_id TEXT NOT NULL,
    version TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    event_id TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (system, record_id)
);

CREATE TABLE IF NOT EXISTS bridge_writes (
    id BIGSERIAL PRIMARY KEY,
    system TEXT NOT NULL,
    record_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    event_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS bridge_writes_echo_idx
    ON bridge_writes (system, record_id, fingerprint, created_at);

CREATE TABLE IF NOT EXISTS bridge_dead_letters (
    route_name TEXT NOT NULL,
    event_id TEXT NOT NULL,
    event_json JSONB NOT NULL,
    error TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at TIMESTAMPTZ,
    PRIMARY KEY (route_name, event_id)
);

CREATE TABLE IF NOT EXISTS bridge_audit (
    id BIGSERIAL PRIMARY KEY,
    route_name TEXT NOT NULL,
    event_id TEXT,
    status TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS bridge_audit_created_idx ON bridge_audit (created_at);
