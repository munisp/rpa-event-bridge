CREATE TABLE IF NOT EXISTS bridge_recording_sessions (
    session_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('recording', 'completed', 'discarded')),
    session_json JSONB NOT NULL,
    workflow_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS bridge_recording_sessions_platform_idx
    ON bridge_recording_sessions (platform, name, status, created_at);

CREATE TABLE IF NOT EXISTS bridge_workflows (
    workflow_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    name TEXT NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('draft', 'validated', 'approved', 'canary', 'active', 'retired')),
    workflow_json JSONB NOT NULL,
    successful_replays INTEGER NOT NULL DEFAULT 0,
    replay_failures INTEGER NOT NULL DEFAULT 0,
    last_replay_error TEXT NOT NULL DEFAULT '',
    last_replay_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    approved_by TEXT,
    approved_at TIMESTAMPTZ,
    promoted_at TIMESTAMPTZ,
    UNIQUE (platform, name, version)
);

CREATE UNIQUE INDEX IF NOT EXISTS bridge_workflows_one_active_idx
    ON bridge_workflows (platform, name) WHERE status = 'active';

CREATE UNIQUE INDEX IF NOT EXISTS bridge_workflows_one_canary_idx
    ON bridge_workflows (platform, name) WHERE status = 'canary';

CREATE INDEX IF NOT EXISTS bridge_workflows_registry_idx
    ON bridge_workflows (platform, name, status, version);
