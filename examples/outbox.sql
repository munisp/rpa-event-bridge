-- Run once on the custom application database.
-- Business code must insert the outbox row in the SAME transaction as its update.
CREATE TABLE IF NOT EXISTS integration_outbox (
    id UUID PRIMARY KEY,
    aggregate_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload JSONB NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS integration_outbox_unpublished_idx
    ON integration_outbox (occurred_at, id) WHERE published_at IS NULL;

-- Example application transaction:
-- BEGIN;
-- UPDATE customers SET status='qualified' WHERE id='CUST-1001';
-- INSERT INTO integration_outbox(id,aggregate_id,event_type,payload)
-- VALUES(gen_random_uuid(),'CUST-1001','customer.changed',
--        '{"name":"Example Ltd","status":"qualified","email":"ops@example.test"}'::jsonb);
-- COMMIT;
