ALTER TABLE bridge_rpa_jobs ADD COLUMN IF NOT EXISTS adapter text NOT NULL DEFAULT 'openrpa';

CREATE TABLE IF NOT EXISTS bridge_control_records (
    kind text NOT NULL,
    id text NOT NULL,
    payload jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(kind,id)
);
CREATE INDEX IF NOT EXISTS bridge_control_records_updated_idx
    ON bridge_control_records(kind,updated_at DESC);

CREATE TABLE IF NOT EXISTS bridge_control_events (
    sequence bigserial PRIMARY KEY,
    event_type text NOT NULL,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS bridge_control_events_type_idx
    ON bridge_control_events(event_type,sequence);
