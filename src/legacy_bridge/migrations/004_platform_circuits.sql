CREATE TABLE IF NOT EXISTS bridge_platform_circuits (
    platform TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'closed'
        CHECK (state IN ('closed', 'open', 'half_open')),
    failure_count INTEGER NOT NULL DEFAULT 0 CHECK (failure_count >= 0),
    generation BIGINT NOT NULL DEFAULT 0 CHECK (generation >= 0),
    half_open_inflight BOOLEAN NOT NULL DEFAULT FALSE,
    opened_until TIMESTAMPTZ,
    last_error TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS bridge_platform_circuits_state_idx
    ON bridge_platform_circuits (state, opened_until);
