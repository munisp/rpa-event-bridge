CREATE TABLE IF NOT EXISTS bridge_rpa_jobs (
    job_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    event_json JSONB NOT NULL,
    target_system TEXT NOT NULL,
    operation TEXT NOT NULL,
    mapped_record_id TEXT,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'processing', 'successful', 'retry', 'failed')),
    robot_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    lease_until TIMESTAMPTZ,
    result_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    error TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS bridge_rpa_jobs_claim_idx
    ON bridge_rpa_jobs (target_system, status, lease_until, created_at);

CREATE INDEX IF NOT EXISTS bridge_rpa_jobs_event_idx
    ON bridge_rpa_jobs (event_id);
