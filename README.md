# Legacy Event Bridge

Open-source, bidirectional synchronization between a custom web application and Salesforce when neither integration can rely on a native API. It uses durable events and database state for reliability, with Playwright browser automation only at the legacy-system boundary.

**Full goals, feature, setup, authentication, OpenRPA, Temporal, and recovery guide: [docs/OPERATIONS.md](docs/OPERATIONS.md).**

## What is implemented

- Bidirectional routes with per-route field ownership.
- NATS JetStream durable event delivery and acknowledgements.
- PostgreSQL event claims, idempotency, record mappings, source snapshots, echo suppression, audit history, and dead letters.
- Deterministic event IDs and safe redelivery.
- Exponential retry with a configurable attempt budget.
- Stale-version rejection and same-version/different-payload conflict detection.
- Shared cross-system record IDs in both directions.
- Configurable Playwright source polling and target write workflows.
- Transactional-outbox publication for the custom application.
- Post-write browser assertions and failure screenshots.
- Reconciliation of visible source/target records.
- Dead-letter replay.
- Stateful in-memory adapters for an end-to-end behavioral demo.
- Isolated native PDF/DOCX/DOC extraction, page-selective PaddleOCR, schema-constrained VLM interpretation, deterministic validation, and durable result events.
- Content-addressed document storage, reference-only events, confined local files, and authenticated, host-allowlisted downloads.
- Managed browser session probes, reauthentication, and atomic credential-state persistence.
- Liveness, readiness, listener/authentication health, and Prometheus metrics.
- Real synthetic transactions through configured target UI workflows.
- Separate high-availability listener, API, gateway, collector, and document-worker Kubernetes deployments.
- Authenticated FastAPI integration endpoints plus synchronous and asynchronous Python SDKs.
- Durable OpenRPA jobs, robot leases, verified completion, and dependency-free OpenRPA script activities.
- APISIX consumer authentication, per-consumer throttling, request IDs, gateway metrics, and tracing.
- OpenTelemetry traces, metrics, and optional logs across API, messaging, browser, document, and robot boundaries.
- Automated API, SDK, OpenRPA, telemetry, unit, and real-Chromium adapter tests.
- Arbitrary registered legacy platforms, per-platform concurrency, worker pools, and platform selection.
- Governed workflow recording, safe Playwright Codegen import, replay validation, approval, canary, activation, and rollback.
- Semantic browser locators and ordered selector fallbacks for UI-change resilience.
- Distributed per-platform circuit breakers with controlled half-open recovery probes.
- Authoritative event lifecycle history and exact filtered event/transition counts.
- Bounded-rate bulk dead-letter replay and complete synchronous/asynchronous workflow SDKs.
- Installable Bridge Control PWA for guided setup, platform/circuit operations, workflow governance, and recovery.
- Document Training Studio for representative samples, reviewer-confirmed values and absent fields, alias decisions, immutable profile drafts, held-out evaluation, and regression comparison.
- Durable Event Action Engine for governed email, HTTPS webhook, OAuth2 API, Slack, Teams, route, robot, inline document-analysis, and external decision-service chains with typed outputs, approvals, bounded retries, evidence, dead letters, and replay.
- Optional Temporal durable, human-approval-gated rollout orchestration outside the event hot path.

## v3 control plane

The installable PWA and synchronous/asynchronous SDKs now cover the complete operating lifecycle:

1. Interactive connector, authentication, store, bus, network, and secret preflight with remediation.
2. Visual route discovery, declarative field-mapping editing, sample-payload previews, and governed change submission.
3. Workflow replay/locator diagnostics, immutable draft revisions, and human-approved vision-assisted selector suggestions.
4. Durable human recovery inbox for authentication, selector, conflict, document, and business failures.
5. Authenticated Server-Sent Events operations feed backed by an ordered PostgreSQL sequence; exact accounting still uses the event ledger.
6. OIDC Authorization Code + PKCE, asymmetric bearer validation, signed HttpOnly sessions, CSRF checks, and viewer/operator/developer/approver/admin RBAC. API keys remain supported.
7. Deduplicated webhook, Slack, Teams, and STARTTLS email rules with durable delivery attempts.
8. Versioned `v1` connector manifests and reusable connector, route, and workflow templates; registration never executes submitted code.
9. Transactional outbox, native Debezium HTTP intake, keyset PostgreSQL polling, acknowledgment-safe JSON/JSONL drops, and adaptive UI polling.
10. Durable reconciliation runs and explicit source-wins, target-wins, merge, and ignore decisions.
11. Managed browser-session records and environment, Kubernetes, Vault, or OpenBao secret references resolved at execution time.
12. Typed configuration validation, immutable SHA-256 artifacts, separation of duties, activation controls, and optional Git commits.
13. Canonical document schemas, governed client terminology, evidence-level validation/review, correction-created profile drafts, and approval-gated publication.
14. Shared durable jobs for OpenRPA, UiPath Orchestrator, Automation Anywhere Control Room, desktop/virtual applications, mainframes, and packaged applications.
15. Governed document training with explicit reviewer decisions, held-out metrics, regression baselines, and separate production activation; this is extraction-policy learning, not automatic model-weight training.
16. Durable mid-workflow document and decision activities: extract canonical PDF/Word fields, call an external versioned rules service with an explicit payload, validate typed results such as non-negative integer days, and resume RPA without repeating completed upstream steps.
16. Versioned business-action rules with safe payload allowlists, sequential/parallel chains, sensitive-step approval, optimistic PostgreSQL leases, per-client/destination concurrency, and durable attempt evidence.

See [docs/OPERATIONS.md](docs/OPERATIONS.md) for security boundaries and operating procedures. `config/production.example.yaml`, `config/synthetic.yaml`, `examples/debezium-http-sink.json`, and `examples/robots/vendor_worker.py` provide deployable starting points.

## Architecture

```text
SDK / custom app / OpenRPA ──► APISIX ──► FastAPI ──┐
                                                    ▼
Custom outbox or UI observations ────────► NATS JetStream ──► route worker ──► Playwright UI writer
Salesforce UI observations ──────────────► NATS JetStream ──► route worker ──► OpenRPA durable job
Document references ─────────────────────► document workers ──► validated canonical result events
NATS/control-plane observations ─────────► isolated action workers ──► email, APIs, routes, and robots
                                                    │                              │
                                                    ▼                              ▼
                       PostgreSQL state, workflows, circuits, ledger, audit, DLQ ◄── robot completion

API, gateway, workers, browsers, documents, and robots ──► OpenTelemetry Collector
NATS, PostgreSQL, APISIX, collector, and bridge metrics ──► Prometheus
```

The bus provides at-least-once delivery. The bridge provides idempotent processing and target-side verification. A user interface cannot participate in a distributed transaction, so a crash immediately after a successful UI save can still cause a retry. Always configure read-before-write checks or target-specific duplicate prevention where the UI permits it.

## Quick start

Requires Python 3.11+.

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
playwright install chromium

# Dependency-free bidirectional behavioral demonstration
legacy-bridge demo

# Unit tests plus real Chromium source/target workflows
pytest
```

Expected demo result: `PASS`, one apply on each system, two suppressed write echoes, and zero dead letters.

## Container smoke test

```bash
docker compose up --build
```

This starts PostgreSQL, NATS with JetStream, migrations, the bridge API, APISIX, an OpenTelemetry Collector, Prometheus, and infrastructure exporters using simulated business-system adapters. It proves deployment wiring without requiring Salesforce credentials. Stop with `Ctrl+C`, then use `docker compose down` when finished.

Local endpoints:

- Installable setup/operations console: `http://127.0.0.1:9080/console/`
- Public gateway: `http://127.0.0.1:9080/api/v1`
- Prometheus: `http://127.0.0.1:9090`
- Collector OTLP/HTTP input: `http://127.0.0.1:4318`
- APISIX metrics: `http://127.0.0.1:9091/apisix/prometheus/metrics`

The Compose-only API key is `local-development-key`; replace it before any shared or production deployment. The bridge API itself is not published to the host, so public traffic must pass through APISIX.

```bash
curl -H 'X-API-Key: local-development-key' \
  http://127.0.0.1:9080/api/v1/routes
```

## Synthetic legacy end-to-end environment

Two disposable browser applications provide real list views, edit forms, verified saves, stable IDs, and incrementing versions:

```bash
docker compose -f docker-compose.yml -f docker-compose.synthetic.yml up --build
```

This override uses `config/synthetic.yaml` for bidirectional Playwright polling and verified writes. It is local-only and uses HTTP service names; do not reuse those endpoints or credentials in production. The same flow is covered by `tests/test_synthetic.py` using real Chromium and an ephemeral HTTP server.

## Public REST API

Enable `api.enabled` and set the environment variable named by `api.api_key_env`. The application authenticates every request with `X-API-Key`, even when APISIX has already authenticated the consumer. The default maximum request size is 1 MiB; the production example raises it to 64 MiB for base64 document intake and aligns the raw-file and gateway limits. OpenAPI documentation is available at `/docs` on the internal API when `docs_enabled` is true.

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/v1/capabilities` | Discover console, document, replay, and Temporal capabilities |
| `POST` | `/api/v1/setup/preview` | Validate a typed setup draft and return deployable YAML without persisting it |
| `GET` | `/api/v1/platforms` | Discover platforms, connectors, worker pools, and policies |
| `GET` | `/api/v1/platforms/{platform}/circuit` | Read closed, open, or half-open circuit state |
| `POST` | `/api/v1/platforms/{platform}/circuit/reset` | Operator reset after the platform is verified healthy |
| `GET` | `/api/v1/routes` | Discover accepted routes and owned fields |
| `POST` | `/api/v1/events` | Durably publish an event; returns HTTP 202 |
| `POST` | `/api/v1/cdc/{source}` | Translate and durably accept a native Debezium envelope |
| `GET` | `/api/v1/auth/me` | Read the authenticated OIDC/API-key subject and roles |
| `GET` | `/api/v1/control/overview` | Read open recovery, reconciliation, and document work |
| `GET` | `/api/v1/control/events/stream` | Authenticated, ordered live operational SSE (headers/cookies only) |
| `POST` | `/api/v1/control/documents/intake` | Store PDF/DOCX/DOC content by SHA-256 and queue reference-only asynchronous analysis |
| `GET` | `/api/v1/control/documents/jobs` | Inspect durable document processing, review, completion, and failure states |
| `GET/POST` | `/api/v1/control/documents/schemas` | List or draft versioned canonical business schemas |
| `GET/POST` | `/api/v1/control/documents/profiles` | List or draft governed client alias/example profiles |
| `GET` | `/api/v1/control/documents/{review_id}/content` | Authenticated no-store original or fixed-layout preview content |
| `GET/POST` | `/api/v1/control/*` | Preflight, mappings, tasks, notifications, catalog, reconciliation, sessions, promotion, documents, selectors, and workflow debugging |
| `GET` | `/api/v1/events/{event_id}` | Route status plus authoritative lifecycle history |
| `GET` | `/api/v1/event-counts` | Exact unique-event and transition counts with filters |
| `GET` | `/api/v1/dead-letters` | List unresolved dead letters by optional route and bound |
| `POST` | `/api/v1/dead-letters/{route}/{event_id}/replay` | Resolve and republish an existing dead letter |
| `POST` | `/api/v1/dead-letters/replay` | Replay a bounded set at a controlled rate |
| `POST` | `/api/v1/orchestrations/rollouts` | Start a Temporal rollout that waits for normal human approval |
| `GET` | `/api/v1/orchestrations/rollouts/{workflow_id}` | Read durable rollout execution status |
| `GET` | `/api/v1/workflows` | List workflow versions and lifecycle state |
| `POST` | `/api/v1/workflow-recordings` | Start a mutable recording session |
| `GET` | `/api/v1/workflow-recordings/{session_id}` | Inspect a recording session |
| `POST` | `/api/v1/workflow-recordings/{session_id}/steps` | Add an action or verification step |
| `POST` | `/api/v1/workflow-recordings/{session_id}/complete` | Create an immutable draft workflow |
| `POST` | `/api/v1/workflows/import/playwright` | Safely convert supported Playwright Codegen to a draft |
| `GET` | `/api/v1/workflows/{workflow_id}` | Read one exact workflow version |
| `POST` | `/api/v1/workflows/{workflow_id}/replay-evidence` | Record isolated replay success or failure |
| `POST` | `/api/v1/workflows/{workflow_id}/replay` | Optional remote replay; disabled by default |
| `POST` | `/api/v1/workflows/{workflow_id}/approve` | Approve a validated workflow |
| `POST` | `/api/v1/workflows/{workflow_id}/canary` | Mark an approved version for controlled staging |
| `POST` | `/api/v1/workflows/{workflow_id}/activate` | Make an approved/canary version active |
| `POST` | `/api/v1/workflows/rollback/{platform}/{name}` | Reactivate the newest validated retired version |
| `POST` | `/api/v1/openrpa/jobs/claim` | Claim the next robot job with a processing lease |
| `POST` | `/api/v1/openrpa/jobs/{job_id}/complete` | Report `successful`, `retry`, or `failed` |

Example event:

```bash
curl -X POST http://127.0.0.1:9080/api/v1/events \
  -H 'X-API-Key: local-development-key' \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: customer-C-1001-version-7' \
  -d '{
    "source": "custom_app",
    "event_type": "record.changed",
    "record_id": "C-1001",
    "version": "7",
    "payload": {"name": "Example Ltd", "status": "qualified"}
  }'
```

The configured route's `fields` list filters untrusted input before publication. Reusing an idempotency key derives the same event ID; an identical current source snapshot returns `status: duplicate` without another publication. A 202 response means durable acceptance, not completion of the target UI transaction. Query event status separately.

Run the API independently from listeners and document workers:

```bash
legacy-bridge run --config config/production.yaml --workload api
```

## Python SDK

The package exports synchronous and asynchronous clients. Both support platform and route discovery, circuit status/reset, event intake, lifecycle history, exact counts, single/bulk dead-letter replay, workflow recording/import/rollout/replay, OpenRPA jobs, document intake/jobs/policies/review/content, training samples/annotations/revisions/evaluations, and event-action rules/previews/runs/approval/dispatch/replay/cancellation.

```python
from legacy_bridge import LegacyBridgeClient

with LegacyBridgeClient("https://gateway.example.com", "replace-with-api-key") as client:
    result = client.publish_event(
        source="custom_app",
        event_type="record.changed",
        record_id="C-1001",
        version="7",
        payload={"name": "Example Ltd", "status": "qualified"},
        idempotency_key="customer-C-1001-version-7",
    )
    print(client.event_status(result["event_id"]))
```

Use `AsyncLegacyBridgeClient` with `async with` and `await` in asynchronous applications. HTTP failures raise `BridgeAPIError` with `status_code` and server `detail`. See `examples/sdk_publish.py`, `examples/sdk_documents.py`, `examples/sdk_training.py`, and `examples/sdk_actions.py` for runnable examples.

## OpenRPA and OpenIAP integration

OpenRPA can participate in both directions without replacing the bridge's durable state:

1. **Robot to bridge:** use the `publish_event.py` script activity to publish a business event.
2. **Bridge to robot:** configure a target with `mode: openrpa`, as shown in `config/openrpa.example.yaml`.
3. The bridge enqueues a PostgreSQL-backed job and waits for verified completion. Existing route retries, claims, audit history, and dead letters remain authoritative.
4. The robot repeatedly calls `claim_job.py`, performs its UI workflow, then calls `complete_job.py` exactly once for the claimed lease owner.
5. Report `successful` only after the UI is verified and a `target_record_id` is known. Report `retry` for a transient problem and `failed` for a permanent data/workflow problem; both require an error.

Install the activities by copying `examples/openrpa/script-activities/legacy_bridge/` into the OpenRPA script-activities directory, preserving the supplied `info.json` and parent registration, then restart OpenRPA. Set these variables on each robot host:

```text
LEGACY_BRIDGE_URL=https://gateway.example.com
BRIDGE_API_KEY=replace-with-api-key
```

Each activity reads input from `rpa_args` and returns JSON through `rpa_result`. A claim returning `None` means no work is available. A lease expiry allows another robot to recover abandoned work; the previous owner can no longer complete it. Job wait timeout does not fabricate a UI receipt and the existing sync engine decides whether to retry.

The integration uses documented HTTP contracts and does not depend on a particular OpenIAP client library version. OpenIAP work-item queues may still be useful inside a larger OpenRPA deployment, but they are not a substitute for the bridge's event claims and dead-letter state. Test the activities and robot workflow against your installed OpenRPA/OpenIAP versions before production rollout.

## Bridge Control PWA

Open `/console/` through APISIX. In addition to guided setup, recording, rollout, and replay, v3 includes preflight, mapping design, workflow debugging, human recovery, live operations, notifications, connector/templates, capture setup, reconciliation, managed sessions, configuration promotion, and robot-adapter workspaces. Document intelligence adds asynchronous intake, durable-job monitoring, affected-field evidence review, secure content retrieval, canonical schemas, client profiles, Training Studio, held-out evaluation, and activation controls. **Event actions** adds a visual governed chain editor, dry-run trigger preview, allowlisted context inspection, step/attempt evidence, sensitive-step approval, and operator recovery.

Use **Continue with OIDC / OAuth2** when OIDC is configured, or API-key compatibility otherwise. OIDC uses Authorization Code + PKCE, a signed Strict/HttpOnly session cookie, and a CSRF token returned by `/api/v1/auth/me`; no token or API key is placed in an SSE query string. Role enforcement remains server-side. Static console assets are public; all API calls remain authenticated. API keys are held in memory and never persisted to browser storage. The compiled PWA and maskable icons are included in the Python package; see `pwa/README.md` to rebuild it.

Setup export still does not mutate a running process. Configuration promotion creates immutable artifacts but does not restart workloads automatically; activation and rollout remain controlled deployment operations.

## Temporal durable rollout orchestration

Temporal adds durable approval waits, timers, and retryable operational activities for long-running workflow releases. It does not replace JetStream delivery, PostgreSQL workflow/ledger/circuit state, or idempotent target writes, and it does not receive event payloads or legacy credentials.

Install `.[temporal]`, set `temporal.enabled: true`, and run `legacy-bridge temporal-worker --config ...`. Start a rollout for a validated workflow through the console or SDK. The normal human approval action signals the waiting execution; activities then perform canary promotion, the observation delay, and activation. See [docs/OPERATIONS.md](docs/OPERATIONS.md#6-temporal-where-it-adds-value).

## APISIX gateway

`gateway/apisix/config.yaml` enables standalone/data-plane mode, and `gateway/apisix/apisix.yaml` defines the `/api/v1/*` route, upstream, consumers, and plugins:

- `key-auth` validates `X-API-Key`; credentials remain forwarded for independent application verification.
- `limit-count` applies 120 requests per 60 seconds per consumer.
- `request-id` correlates gateway and application requests.
- `prometheus` exports gateway and upstream metrics on port 9091.
- `opentelemetry` exports gateway spans through OTLP/HTTP.

Replace every local consumer key, restrict the gateway with HTTPS at an ingress or load balancer, and keep the upstream API private. Do not expose the APISIX Admin API or metrics port publicly. Tune rate limits and upstream timeouts from measured traffic and UI processing time.

## OpenTelemetry and Prometheus

Set `telemetry.enabled: true` and `telemetry.otlp_endpoint` (or its environment-expanded equivalent) to the collector's OTLP/HTTP base URL, for example `http://otel-collector:4318`. `sample_ratio` controls parent-based trace sampling. `export_logs` optionally adds OTLP logs to traces and metrics.

Instrumentation covers FastAPI, HTTPX, asyncpg, NATS publication/consumption, route processing, source polling, Playwright authentication and writes, document acquisition, Docling, PaddleOCR, VLM, OpenRPA jobs, and synthetic checks. W3C `traceparent` headers connect producers and consumers across NATS. Event payloads, passwords, API keys, and browser credentials are not added to trace attributes.

The supplied collector exposes:

- OTLP/HTTP on `4318`.
- Exported application metrics in Prometheus format on `8889`.
- Collector-internal metrics on `8888`.
- Health checks on `13133`.

`examples/prometheus.yml` scrapes every Compose service. `examples/prometheus-kubernetes.yml` discovers bridge, APISIX, and collector pods; add installation-specific ServiceMonitors or scrape jobs for NATS and PostgreSQL. Existing application Prometheus metrics remain available on port 8080.

The example collector uses a `debug` exporter for traces and logs so local deployment needs no external backend. **It is not durable production trace storage.** Before production, configure authenticated TLS exporters for your tracing/logging backend, collector queues and storage appropriate to expected volume, retention, and alerts for export failures. Validate metric cardinality and sampling under load.

## Configure the real integration

1. **Reconfirm API availability.** If a Salesforce or custom-app API can safely be enabled, prefer it over UI automation.
2. Copy the configuration template:

   ```bash
   cp config/production.example.yaml config/production.yaml
   cp .env.example .env
   ```

3. Set the environment variables. Do not commit `.env`, passwords, or browser storage-state files.
4. Replace every example CSS selector and workflow with selectors tested against your exact applications. Salesforce Lightning labels and DOM structure vary between orgs and releases.
5. Implement the custom-app transactional outbox using `examples/outbox.sql`. The business update and outbox insert must share one database transaction.
6. Create a Salesforce list view that exposes only records eligible for synchronization, with a stable record ID and a monotonically increasing version such as `LastModifiedDate`.
7. Validate and start:

   ```bash
   legacy-bridge validate --config config/production.yaml
   legacy-bridge migrate --config config/production.yaml
   legacy-bridge run --config config/production.yaml --workload listeners
   ```

## Route design

Each route declares one event type, direction, target operation, and owned fields:

```yaml
routes:
  - name: custom_customer_to_salesforce
    event_type: customer.changed
    source: custom_app
    target: salesforce
    operation: upsert_customer
    fields: [name, status, email]
    allow_stale: false
```

Use separate routes for different object types. Do not give both directions ownership of a field unless a clear conflict policy exists. The engine detects stale or conflicting source versions; it cannot infer business ownership on its own.

## Multiple legacy platforms and worker isolation

A platform identifier is a lowercase, underscore-safe name such as `legacy_erp`, `claims_portal`, or `finance_system`; the engine is not limited to Salesforce and one custom app. Register its source/target connector, routes, and operational policy:

```yaml
platforms:
  legacy_erp:
    display_name: Legacy ERP
    owner: erp-operations
    worker_pool: erp-workers
    max_concurrency: 2
    circuit_breaker:
      enabled: true
      failure_threshold: 3
      recovery_timeout_seconds: 60
```

Existing v2.x configurations remain valid: missing registry entries are inferred from `sources` and `targets`. `max_concurrency` limits target calls per runtime process. Use `--platform legacy_erp` repeatedly to assign a listener process to selected source and target platforms; route workers are selected by target and source listeners by source. For strict machine-level isolation, deploy separate worker pools with separate configuration and process selectors. Unknown or disabled platform selections fail validation rather than silently running without a listener.

## Browser workflows

Supported workflow actions:

- `goto`
- `click`
- `fill`
- `press`
- `select_option`
- `wait_for_selector`
- `wait_for_url`
- `wait_for_timeout`
- `assert_text`
- `screenshot`

Prefer semantic locators where possible: `role` (with optional accessible `name`), `label`, `text`, `test_id`, and `placeholder`. A step can instead use `selector`. Add ordered `selector_candidates` fallbacks for equivalent stable DOM anchors; authentication probes and target-ID capture also support fallback lists. The adapter tries the primary locator and each fallback in order. Do not use broad text or frequently generated CSS classes as the only anchor.

Example:

```yaml
- action: fill
  label: Email
  selector_candidates: ["input[name=Email]", "#email"]
  value: "{{ payload.email }}"
- action: click
  role: button
  name: Save
  selector_candidates: ["button[name=SaveEdit]", "[data-testid=save]"]
```

Templates can reference:

```text
{{ event.source_record_id }}
{{ event.event_id }}
{{ event.correlation_id }}
{{ payload.field_name }}
{{ mapped_record_id }}
{{ env.ENVIRONMENT_VARIABLE }}
```

`mapped_record_id` is the previously linked target-system ID. For a create operation, capture the new target ID using either:

```yaml
target_id_from_url_regex: "/Contact/([a-zA-Z0-9]{15,18})"
```

or:

```yaml
target_id_selector: ".record-id"
target_id_attribute: data-record-id
```

Always add `verify` assertions. A click succeeding does not prove that Salesforce accepted the business update.

### Recorded and versioned workflows

Operations may reference `workflow_name` instead of inline `steps`. The target then loads the active immutable version from PostgreSQL. There are two governed capture paths:

1. Call `POST /api/v1/workflow-recordings`, append action/verification steps, then complete the session.
2. Generate a Playwright script with Codegen and submit it to `POST /api/v1/workflows/import/playwright`.

The importer uses restricted AST parsing and supports only the documented page/locator actions and assertions. It never executes submitted Python and rejects arbitrary evaluation or unsupported actions. Mark sensitive inputs with `sensitive_env` or Codegen `sensitive_fields`; stored values become `{{ env.ENVIRONMENT_VARIABLE }}` references. Obvious password/token/secret fields cannot be persisted as captured plaintext.

A completed recording is a `draft`. Replay the exact version in an isolated environment with a non-production canary event:

```bash
legacy-bridge workflow-replay --config config/production.yaml \
  --workflow-id WORKFLOW_ID --event-file canary-event.json \
  --mapped-record-id OPTIONAL_EXISTING_TARGET_ID
```

At least one verification step is required. Consecutive successful replays move the draft to `validated` at the configured threshold; a failure resets the count and revokes approval. Approve the validated version, optionally mark it `canary` for controlled staging, then `activate` it. Activation retires conflicting active/canary versions. Canary is a governance stage, not an automatic percentage-based traffic splitter. Rollback selects the newest previously retired version with sufficient successful replay evidence.

Remote `POST /workflows/{id}/replay` returns HTTP 409 unless `api.allow_workflow_replay` is explicitly enabled. Keep it disabled on the public production API and prefer the isolated CLI workload.

## Event capture choices

### Preferred: transactional outbox

The custom application writes an outbox row atomically with its business change. The bridge publishes the row, records its snapshot, and only then sets `published_at`. A crash can republish the same ID, which the route claim deduplicates.

### Alternative: UI polling

Playwright reads a stable list view. The bridge compares version and field fingerprints against PostgreSQL snapshots and emits only changed records. If no version exists, a SHA-256 payload fingerprint is used.

UI polling is **near-real-time synthetic event generation**, not a true event stream. It can miss transient intermediate values and is not suitable for reliably detecting deletions or high-frequency changes.

## Operations

### Legacy outages and UI changes

Each registered platform has a distributed circuit stored in PostgreSQL, shared by listener and target workers:

- Transient source/target failures increment the consecutive failure count. Success resets it.
- At `failure_threshold`, the circuit opens until `recovery_timeout_seconds` expires.
- While open, source polls and target calls are deferred without contacting the legacy UI. Circuit-deferred target deliveries do not consume `processing.max_attempts`.
- After the timeout, one half-open recovery probe is allowed; competing workers back off. Success closes the circuit, while failure reopens it.
- Generation tokens prevent a stale in-flight result from changing newer circuit state.
- A permanent validation, business, mapping, or selector response proves the UI was reachable and does not count as an outage. It follows the normal dead-letter path.

For a source outage, no new observations can be fetched. A transactional outbox retains changes for later polling; UI polling may miss transient intermediate states and cannot reliably reconstruct deletions. Existing NATS events continue to their targets. Listener freshness/readiness and circuit metrics expose the outage.

For a target outage, existing durable events retry with exponential backoff and circuit-aware delays. Actual failed attempts still consume the configured budget and eventually enter the dead-letter queue. Correct the platform or workflow before replay. Use `GET /api/v1/platforms/{platform}/circuit` for status; reset through the API only after verifying that the platform is healthy.

For a UI change, run selector regression tests, record/import a new immutable version, replay it against staging, then approve and activate it. Roll back to a validated retired version if necessary. Selector fallbacks handle equivalent anchor changes, not arbitrary business-flow redesigns.

### Exact event accounting

`bridge_event_ledger` is the authoritative lifecycle history. It stores no event payload. Each idempotent row contains event/route/source/target/type, transition, attempt, timestamp, and bounded failure or completion metadata; target record, workflow version, and robot ID are included when available.

```bash
curl -G -H 'X-API-Key: local-development-key' \
  http://127.0.0.1:9080/api/v1/event-counts \
  --data-urlencode 'platform=salesforce' \
  --data-urlencode 'transition=completed' \
  --data-urlencode 'occurred_after=2026-12-01T00:00:00Z'
```

The response contains `event_count` (distinct event IDs matching the filters) and `transition_count` (matching lifecycle rows). Filters are platform, route, transition, event type, and an inclusive `occurred_after`/exclusive `occurred_before` UTC-aware time window. `GET /api/v1/events/{event_id}` includes ordered history. Prometheus counters are operational aggregates and must not be used as the exact accounting source. If retention deletes ledger rows, historical counts cover only retained data.

### Reconciliation

Run one route at a time. Reconciliation compares the currently visible source and target views and queues corrections for missing or divergent target records:

```bash
legacy-bridge reconcile --config config/production.yaml \
  --route custom_customer_to_salesforce --limit 100
```

Start the normal runtime afterward to consume queued corrections. Outbox-only adapters are event streams, not full-record views, so reconciliation requires a source/target UI view.

### Dead-letter replay

Inspect `bridge_dead_letters`, the audit records, the NATS DLQ subject, and any failure screenshot. Correct the selector, mapping, validation, or data problem first. Then:

```bash
legacy-bridge replay --config config/production.yaml \
  --route custom_customer_to_salesforce --event-id EVENT_UUID
```

The replay command resets the processing claim and republishes the original event. Run the normal service to process it.

For controlled recovery of multiple failures, use the API or SDK:

```python
result = client.replay_dead_letters(
    route="custom_customer_to_salesforce", limit=100,
    rate_per_second=5, actor="operator@example.com",
)
```

`limit` is capped at 500 and `rate_per_second` at 100. Replay stops on the first publication error and returns the replayed item IDs and bounded error detail. Rate-limit recovery to what the legacy UI and robots can sustain; do not dump an entire backlog into an already degraded platform.

### PostgreSQL tables

| Table | Purpose |
|---|---|
| `bridge_claims` | Event processing status, attempts, and leases |
| `bridge_mappings` | Route versions and shared cross-system record links |
| `bridge_snapshots` | Last published source version and fingerprint |
| `bridge_writes` | Short-lived write-echo suppression records |
| `bridge_dead_letters` | Failed events and resolution state |
| `bridge_audit` | Publication, retry, completion, conflict, and reconciliation history |
| `bridge_rpa_jobs` | Durable robot jobs, ownership, attempts, leases, results, and errors |
| `bridge_recording_sessions` | Mutable workflow capture buffers |
| `bridge_workflows` | Immutable workflow versions, replay evidence, approval, and rollout state |
| `bridge_platform_circuits` | Shared circuit state, generations, and half-open probe ownership |
| `bridge_event_ledger` | Exact idempotent event lifecycle history and accounting metadata |
| `bridge_control_records` | Durable preflight, recovery, notification, catalog, reconciliation, session, promotion, document, and selector records |
| `bridge_control_events` | Cross-replica ordered operational event history for authenticated SSE |

`002_rpa_jobs.sql` adds robot jobs, `003_workflows.sql` adds recording/workflow governance, `004_platform_circuits.sql` adds shared outage state, `005_event_ledger.sql` adds exact event accounting, and `006_control_plane.sql` adds generic robot adapter identity and the v3 control plane. `legacy-bridge migrate` applies all packaged SQL migrations in order. Add retention jobs for old audit, write, terminal robot-job, control-event, and ledger rows only after establishing compliance and historical-reporting requirements.

## PDF and Word document intelligence

Document analysis is an asynchronous sidecar, not work inside a browser/RPA listener. A capture workflow stores the document and publishes a reference; extraction, validation, review, and result publication run independently. When a target write needs extracted values, split the robot workflow into **capture** and **commit**: capture ends after `document.uploaded`, and the validated `document.analyzed` route drives commit. Review-required documents never publish before approval.

Supported inputs are PDF, DOCX, and legacy OLE DOC. Real signatures are checked rather than trusting filename extensions. Native PDF text and OOXML Word paragraphs, tables, headers, and footers are used first. Embedded Word images are OCR-eligible, mixed PDFs render only pages below `min_page_text_chars`, and isolated headless LibreOffice converts DOC or a DOCX that needs fixed-layout rendering. Unsupported, encrypted, malformed, oversized, over-page-limit, and unsafe container inputs are rejected.

### Content-addressed intake

`POST /api/v1/control/documents/intake` accepts exactly one of `content_base64` or an existing `document_ref`. Originals are deduplicated by SHA-256 under `documents.repository_dir`; JetStream events carry only metadata and the reference. Path/URL intake remains available for existing deployments, and those documents are adopted into the repository before analysis. Relative paths stay confined to `documents.input_dir`; downloads require HTTPS and an exact hostname in `allowed_hosts`.

```python
from legacy_bridge import LegacyBridgeClient

with LegacyBridgeClient("https://gateway.example.com", "replace-with-api-key", timeout=60) as client:
    job = client.submit_document(
        "invoice-1042.pdf", "CUS-1042",
        source="custom_app", client_id="acme", document_type="invoice",
        schema_id="invoice-canonical", profile_id="acme-invoice",
    )
    print(job["job_id"], job["status"])
```

`AsyncLegacyBridgeClient` exposes the same document methods. See `examples/sdk_documents.py`. The returned job is durable and can be tracked with `get_document_job(job_id)` or `list_document_jobs(status="review_required")`. States are `queued`, `processing`, `review_required`, `completed`, `failed`, `dead_letter`, and `rejected`.

### Canonical schemas and governed client profiles

A canonical schema defines business field names independently of any client's labels. A client mapping profile adds aliases, required-field overrides, date formats, and approved semantic examples. Start with `examples/document_schema.json` and `examples/document_profile.json`.

```python
import json
from pathlib import Path

schema = json.loads(Path("examples/document_schema.json").read_text())
schema["created_by"] = "integration-developer"
created = client.create_document_schema(schema)
client.activate_document_schema(
    created["schema_id"], version=created["version"], actor="document-approver",
)

profile = json.loads(Path("examples/document_profile.json").read_text())
profile["created_by"] = "integration-developer"
created_profile = client.create_document_profile(profile)
client.activate_document_profile(
    created_profile["profile_id"], version=created_profile["version"], actor="document-approver",
)
```

Creation always creates an immutable `draft`; execution resolves only `active` versions. Activating a draft retires the previous active revision of that policy ID and requires a different actor from its creator. A newer draft never hides an older active version. Explicit `schema_version`/`profile_version` intake options support exact-version evaluation and rollback testing.

Extraction tries normalized schema/profile aliases and client examples before semantic VLM interpretation. Ambiguous aliases and unknown semantic keys are not guessed into canonical fields. Deterministic normalization supports strings, integers, numbers, booleans, dates, datetimes, and email; validation covers required values, patterns, ranges, allowed values, date ordering, and sum-equals rules.

### Evidence, review, and controlled learning

Every canonical field retains its normalized and raw values, confidence, status, source label, page, method, excerpt, and bounding box when available. Only affected fields require correction. Approval reruns all deterministic rules and blocks error-severity findings; warnings remain visible. Rejection keeps the result unpublished.

```python
review = client.correct_document(
    "REVIEW_ID", {"total": 1680},
    aliases={"total": ["Amount payable"]}, actor="reviewer-one",
)
client.approve_document(review["review_id"], actor="document-approver")
```

Approved alias suggestions create a **draft client profile**, never an automatic production change. The console's Document intelligence workspace includes intake, durable jobs, evidence-backed review, secure original/preview retrieval, schema/profile drafts, and separate activation. `document_content(review_id, preview=True)` returns bytes through the authenticated no-store content API.

### Document Training Studio

Use **Document intelligence → Training Studio** to teach extraction policy through governed evidence:

1. Define canonical fields, types, required constraints, and validation rules in the visual schema editor.
2. Upload representative client PDF/DOCX/DOC samples and pin the exact schema/profile versions. Samples are processed through the existing pipeline but never publish business events.
3. Inspect extraction evidence, confirm expected canonical values, accept or reject source-label aliases, and explicitly mark fields absent when the document legitimately has no value. A field cannot have both an expected value and an absent decision.
4. Build an immutable draft mapping-profile revision from a reviewed training sample. Accepted aliases and a bounded approved example are added; rejected labels remain excluded. Nothing activates automatically.
5. Annotate a disjoint **evaluation** split and reprocess those held-out documents under the candidate policy. Scores include per-field accuracy, exact-document matching, required-field completion, validation-pass rate, and human-review rate. Absent-field decisions participate in scoring.
6. Compare against a baseline only when it uses the same schema and held-out sample set. Have a different approver activate the candidate profile after review.

Evaluation samples, schema, and profile must share the same client and document type. The service stores originals by content hash, returns them through authenticated `no-store` responses, and records exact policy/sample lineage. Training is controlled extraction-policy improvement; it does not fine-tune model weights or allow production mappings to learn silently.

The sync/async SDK exposes `create_training_sample`, `list_training_samples`, `training_content`, `annotate_training_sample`, `build_training_revision`, `evaluate_training_policy`, and `list_document_evaluations`. See `examples/sdk_training.py`.

Result events include canonical fields, field evidence, exact policy versions, validation findings, references, and optional text preview. `include_text_preview` defaults to `false`. Document bytes, sensitive values, and full source text are not put in telemetry or ordinary logs.

### Deployment and resource bounds

Install model dependencies and run the isolated workload:

```bash
pip install -e '.[documents]'
legacy-bridge run --config config/production.yaml --workload documents
```

`Dockerfile.documents` includes LibreOffice Writer and is the CPU baseline. Prefetch and regression-test model artifacts; build and test a device-specific image before enabling GPUs. Keep OCR/VLM/conversion processes out of listener pods.

The API and every document-worker replica must mount the **same encrypted ReadWriteMany volume** at the configured documents root so intake, workers, and content downloads see one repository. `deploy/api.yaml` and `deploy/document-workers.yaml` both reference `legacy-bridge-documents`; provision that PVC for the target storage class and include it in backup, retention, and restore drills.

The production example uses a 45 MiB raw-file limit and a 64 MiB API/APISIX request limit, leaving room for base64 expansion and JSON metadata. If either document size or intake encoding changes, align `documents.max_file_bytes`, `api.max_request_bytes`, APISIX `client_max_body_size`, ingress limits, and client timeouts. Existing `document_ref` intake does not require large request bodies.

`worker_concurrency` bounds jobs per process; `native_concurrency`, `ocr_concurrency`, `vlm_concurrency`, and `conversion_concurrency` isolate resource pools. `per_client_concurrency` prevents one tenant from monopolizing a worker, and `job_timeout_seconds` bounds the complete job. `word_conversion_timeout_seconds` separately bounds LibreOffice. Limits are per process, so multiply by replicas when sizing CPU, RAM, GPU, and downstream VLM capacity. Multiple consumers share one durable JetStream consumer name per trigger.

Before broad rollout, use Training Studio's held-out set to compare field accuracy, exact-document matches, required completion, validation passes, human-review rate, and regressions. Also measure page-level OCR recall, latency, and cost by method. Activate a new policy for a small client cohort first and retain the prior active version for controlled rollback.

## Event Action Engine

Event actions run **business automation** after matching bridge events. They are separate from deduplicated operational notifications: an action can create an ERP payable, call a client API, execute an existing target adapter, or run an approval-gated email/webhook chain.

### Rules, matching, and payload safety

A versioned rule contains event patterns, optional conditions, a dotted-path payload allowlist, and one or more steps. Conditions support `eq`, `ne`, `in`, `contains`, `exists`, `gt`, `gte`, `lt`, `lte`, and wildcard `matches`. Only the latest active version of each rule enqueues work. Saving creates an immutable draft; activation requires a different approver and retires the previously active version.

Step kinds are `email`, `webhook`, `oauth2_api`, `slack`, `teams`, `route`, `robot`, `document_analysis`, and `decision_service`. Templates use bounded dotted lookups such as `{{ payload.fields.invoice_number }}` rather than executable expressions. The durable run retains event metadata and only allowlisted payload paths. Raw content and common credential keys are excluded, including nested secret/token/password fields.

For document automation that needs canonical extracted fields, trigger on the configured result event—normally `document.analyzed`. The operational `document.approved` live event deliberately contains review metadata, not the mapped business payload. Route and robot steps call the registered target adapter directly and set `_bridge_action_depth: 1`; they do not recursively publish another bridge event.

### Mid-workflow PDF extraction and external healthcare decisions

Use a **sequential** chain when an RPA journey reaches a document and a later screen needs a governed calculation:

1. An optional route/robot step reaches the document or records its reference. The trigger payload carries `document_ref`, a confined `document_path`, or an authenticated HTTPS `document_url`, plus `client_id`, `document_type`, and optional exact schema/profile versions. The original `source_record_id` remains the customer/episode association; the bridge never guesses it from document text.
2. `document_analysis` resolves the same active canonical schema and customer mapping profile used by normal document intake. It reuses the document fetcher, content-addressed repository, pipeline, and worker/client concurrency limits inside the isolated action workload. It does not publish another business event.
3. Typed outputs map approved canonical values into safe `payload.*` paths—for example `fields.admission_date` to `payload.clinical.admission_date`. If extraction is invalid or review-required, the run stops, registers the normal document-review task, and never calls the rules service or subsequent RPA step.
4. `decision_service` sends only its explicit JSON `payload`. Healthcare rules, clinical logic, and rule-set versioning remain in the external service; they are not embedded in the bridge. HTTPS, exact host allowlisting, secret environment references, OAuth2, stable idempotency, response-size limits, and existing retry classification apply.
5. The response must be a JSON object with a string outcome at `decision_path` (default `decision`). `allowed_decisions` continue, `review_decisions` wait for a different approver, and rejected or unknown outcomes permanently stop the chain. After approval, the service is called again with the same step idempotency key so its current decision can be revalidated; approval is not a blanket bypass.
6. The response `outputs` are both the response allowlist and the RPA input mapping. Unmapped fields never enter durable event context. Values are validated atomically as string, finite number, integer, boolean, ISO date, timezone-aware datetime, object, or array, with optional numeric bounds. Secret-like, raw-document, operational, and non-`payload.*` targets are rejected.
7. A later route/robot operation reads mapped values normally—for example a Playwright fill value of `{{ payload.authorized_days }}`. Completed document/decision steps are skipped on later retries, so an RPA retry reuses the persisted days calculation. A process crash before the success record can still repeat an external side effect under at-least-once semantics; receivers must deduplicate the stable `Idempotency-Key`.

A minimal external response is:

```json
{"decision":"allow","days":4,"rule_set_version":"hc-2026.11"}
```

With this output mapping, only the calculation and rule lineage are retained:

```json
[
  {"source":"days","target":"payload.authorized_days","data_type":"integer","required":true,"minimum":0,"maximum":365},
  {"source":"rule_set_version","target":"payload.decision.rule_set_version","data_type":"string","required":true}
]
```

Start from `examples/healthcare_decision_rule.json` and its zero-side-effect preview in `examples/sdk_healthcare_workflow.py`. The external service must implement the healthcare calculation, authenticate the bridge, validate the episode, deduplicate retries, and return its own rule-set version. The bridge orchestrates and validates; it does not make an independent clinical determination.

### Chains, retries, approvals, and recovery

- `sequential` chains execute in order. With `stop_on_failure: true`, a transient retry leaves later steps pending; only permanent failure/dead letter skips them. With it disabled, independent later work can continue.
- `parallel` chains run due steps together, bounded by worker, client, and destination semaphores. State-producing `document_analysis` and `decision_service` steps are rejected in parallel mode.
- Timeouts, network errors, HTTP 408/425/429, and 5xx responses are retryable with bounded exponential backoff. Other 4xx responses and configuration/validation errors are permanent.
- Sensitive steps and dynamic decision review outcomes wait in `awaiting_approval`; the rule creator cannot approve their own sensitive execution. Outputs are not mapped until a review outcome is approved and revalidated.
- Every attempt records timestamps, outcome, stable step idempotency key, optional HTTP status, and bounded redacted response evidence.
- Operators can cancel unfinished runs and replay only failed, dead-lettered, or cancelled runs. Replay deliberately creates a new run and idempotency scope.

Delivery is **at least once, not exactly once**. HTTP receivers must deduplicate the `Idempotency-Key` header and email/other destinations need an appropriate business deduplication strategy. The original event/rule version determines the run key; each step appends its stable step ID. A crash after an external side effect but before recording success can repeat that side effect.

### Deployment and outbound security

Enable the engine and run a separate worker pool:

```yaml
actions:
  enabled: true
  dispatch_interval_seconds: 1
  lease_seconds: 120
  dispatch_batch_size: 100
  worker_concurrency: 4
  per_client_concurrency: 2
  per_destination_concurrency: 2
  max_step_attempts: 10
  max_backoff_seconds: 300
  max_response_bytes: 262144
  allowed_hosts: [erp.example.com, auth.example.com, hooks.slack.com, rules.example.com]
```

```bash
legacy-bridge run --config config/production.yaml --workload actions
```

Use `deploy/action-workers.yaml` for an isolated two-replica pool. Background dispatch does not run in `listeners`, `documents`, or `api` workloads; the authenticated manual-dispatch endpoint remains available for controlled operations. PostgreSQL revision-checked leases prevent concurrent dispatchers from owning one run, and expired leases recover abandoned work.

All HTTP destinations and OAuth2 token endpoints require HTTPS, exact `actions.allowed_hosts` hostname membership, no URL-embedded credentials, and no redirects. Use `secret_env` for secret destination URLs, `env:NAME` for secret header values, and client ID/secret environment references for OAuth2. Tokens and secret destinations are resolved only at execution and are not persisted in run evidence. Email uses the configured SMTP/STARTTLS account. Keep all values in the action workers' secrets manager and grant only required network egress.

Start from `examples/action_rule.json` and `examples/sdk_actions.py`; for the healthcare chain use `examples/healthcare_decision_rule.json` and `examples/sdk_healthcare_workflow.py`. The sync/async SDK supports rule save/list/activation, dry-run preview, run list/get, manual dispatch, approval, replay, and cancellation. The PWA's **Event actions** workspace provides the same operating flow with a visual chain editor, typed output mappings, decision policies, and attempt timeline.

## Legacy authentication

`browser.authentication` defines an authenticated-session probe and login workflow. The bridge checks for an existing authenticated page before replaying login steps. Browser state is persisted atomically with owner-only permissions. Authentication failures affect readiness and increment a critical metric.

CAPTCHA and MFA are not bypassed. If either is mandatory, provide an approved attended recovery process and alert operations when automation cannot continue. Use dedicated least-privilege accounts and keep credentials in the platform secret manager.

## Availability and revenue monitoring

When availability is enabled, each runtime exposes:

- `/live`: process liveness.
- `/ready`: listener freshness and authentication readiness.
- `/health`: instance, listener, heartbeat, and authentication detail.
- `/metrics`: Prometheus metrics.

`deploy/listeners.yaml` starts two listener replicas with zone spreading, `maxUnavailable: 0`, disruption protection, and probes. `deploy/api.yaml`, `deploy/apisix.yaml`, and `deploy/otel-collector.yaml` provide separate two-replica integration and telemetry pools. `deploy/document-workers.yaml` starts an isolated document pool. The document pool can be unavailable without blocking already queued revenue events.

For true HA, provision a three-node NATS JetStream cluster and highly available PostgreSQL across failure domains, then set `bus.replicas: 3`. The supplied Docker Compose file is a single-host smoke test, not an HA deployment.

Configure `availability.synthetic_routes` only for routes that write dedicated non-revenue canary records. The monitor publishes a real event, waits for the actual route worker and target UI verification, and records success, failure, and latency. Source polling health is monitored separately. See `deploy/README.md`, `examples/prometheus.yml`, and `examples/alerts.yml` for deployment and paging rules.

## Production controls

- Use dedicated least-privilege integration accounts.
- Put NATS and PostgreSQL on private networks and enable TLS/authentication.
- Store secrets in a secrets manager; `.env` is only a local example.
- Use persistent encrypted storage for browser state and restrict artifact access.
- Do not bypass CAPTCHA or MFA. Configure an approved attended reauthentication procedure.
- Alert on dead letters, repeated retries, old source snapshots, and growing queues.
- Run Salesforce-release selector regression tests before each production release.
- Measure sustainable records per hour and backlog recovery before promising latency.
- Restrict event scope and field ownership before enabling bidirectional writes.

## Known boundaries

This is a working integration engine and configurable adapter framework, not a plug-and-play Salesforce connector. Real URLs, credentials, business validation behavior, object mappings, selectors, and OpenRPA workflows are environment-specific and must be supplied and tested. Container orchestration, real OpenRPA/OpenIAP execution, live legacy-system workflows, and production Docling/PaddleOCR/VLM inference require validation in their target environments. End-to-end exactly-once UI writes, reliable deletion detection, absolute 100% availability, and arbitrary simultaneous field ownership are intentionally not claimed.

## License

MIT
