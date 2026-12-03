CREATE TABLE IF NOT EXISTS bridge_event_ledger (
    event_id TEXT NOT NULL,
    route_name TEXT NOT NULL DEFAULT '',
    transition TEXT NOT NULL CHECK (transition IN (
        'received', 'accepted', 'duplicate', 'published', 'processing', 'retry',
        'completed', 'dead_letter', 'replayed', 'ignored', 'echo_suppressed', 'stale_ignored'
    )),
    source TEXT NOT NULL,
    target TEXT,
    event_type TEXT NOT NULL,
    source_record_id TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0 CHECK (attempt >= 0),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    target_record_id TEXT,
    workflow_id TEXT,
    workflow_version INTEGER,
    robot_id TEXT,
    detail TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (event_id, route_name, transition, attempt)
);

CREATE INDEX IF NOT EXISTS bridge_event_ledger_time_idx
    ON bridge_event_ledger (occurred_at, event_id);
CREATE INDEX IF NOT EXISTS bridge_event_ledger_source_idx
    ON bridge_event_ledger (source, transition, occurred_at);
CREATE INDEX IF NOT EXISTS bridge_event_ledger_target_idx
    ON bridge_event_ledger (target, transition, occurred_at);
CREATE INDEX IF NOT EXISTS bridge_event_ledger_route_idx
    ON bridge_event_ledger (route_name, transition, occurred_at);
CREATE INDEX IF NOT EXISTS bridge_event_ledger_type_idx
    ON bridge_event_ledger (event_type, transition, occurred_at);
