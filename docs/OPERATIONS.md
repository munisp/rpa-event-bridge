# Legacy Event Bridge — Goals, Features, and Operations

## 1. Platform goal

Legacy Event Bridge connects legacy web systems that cannot provide a suitable native integration API. Its primary use case is bidirectional Salesforce/custom-application synchronization, but the registry accepts any validated platform name and connector assignment.

The platform separates business events from UI automation:

- PostgreSQL is authoritative for claims, mappings, workflow governance, circuit state, audits, dead letters, and exact event history.
- NATS JetStream provides durable, at-least-once event delivery.
- Playwright and OpenRPA operate at the legacy UI boundary.
- APISIX protects and observes the public API and serves the setup console.
- OpenTelemetry traces the integration path; Prometheus supplies operational aggregates.
- Temporal optionally orchestrates long-running, human-governed workflow releases.

The design does **not** claim exactly-once UI transactions, absolute 100% uptime, or reliable detection of deletions through UI polling. A crash after a legacy UI save but before acknowledgement can produce a retry. Use target-side idempotency, read-before-write checks, stable record identifiers, and post-write verification.

## 2. Feature inventory

### Integration and event authority

- Arbitrary registered platforms with Playwright, transactional-outbox, Debezium CDC, database polling, file-drop, simulated, and durable robot connectors.
- Bidirectional routes with explicit event types, operations, allowed payload fields, and declarative mappings.
- Interactive preflight, live operational SSE, durable human recovery, reconciliation, and configuration promotion.
- Versioned connector manifests and reusable connector/route/workflow templates.
- Deterministic event IDs and idempotency keys.
- Per-platform concurrency limits and selectable worker pools.
- Durable retries, dead letters, single replay, and bounded-rate bulk replay.
- Exact event and transition counts plus ordered per-event lifecycle history.
- Mapping, snapshot, write-echo suppression, stale-version, and conflict handling.
- Distributed closed/open/half-open circuits with one controlled recovery probe.

### UI workflow governance

- Server-side recording sessions that compile to immutable workflow versions.
- Restricted Playwright Codegen import; submitted Python is not executed.
- Semantic role/label/text/test-id locators and ordered selector fallbacks.
- Verification steps, isolated replay, replay evidence, human approval, canary, activation, and rollback.
- Failed replay evidence resets consecutive successes and revokes approval.
- Active workflow lookup by platform, name, and operation.

### Document intelligence

- Durable document jobs, reference-only triggers, review-gated result events, and exact policy lineage.
- Native PDF/DOCX extraction, legacy DOC conversion, embedded-image OCR, page-selective mixed-PDF OCR, Docling, PaddleOCR, and schema-constrained VLM interpretation.
- Versioned canonical schemas and client profiles with immutable drafts, active-only execution, and creator/approver separation.
- Per-field values, confidence, source labels, page/bounding-box evidence, deterministic normalization, and cross-field validation.
- Correction-created alias drafts that never activate automatically.
- Training Studio samples with expected values, accepted/rejected aliases, explicit absent-field decisions, secure original retrieval, and immutable draft revisions.
- Held-out evaluation with per-field accuracy, exact-document matches, required completion, validation-pass rate, human-review rate, and compatible regression baselines.
- Separate native, OCR, VLM, and LibreOffice resource pools, per-client limits, and full-job deadlines.
- Isolated document workers so model/OCR/conversion work cannot stall mission-critical listeners.
- Content-addressed storage, host allowlisting, HTTPS defaults, local-path confinement, signature checks, and input/container limits.

### Event actions

- Immutable, separately approved event-pattern rules with conditions and recursive payload allowlisting.
- Email, HTTPS webhook, OAuth2 client-credentials API, Slack, Teams, existing route target, robot target, inline document-analysis, and external decision-service steps.
- Sequential or parallel chains, stop-on-failure policy, sensitive-step and dynamic-decision approval, bounded retry/backoff, and timeout/status classification. Document/decision state producers require sequential mode.
- Typed, bounded, atomic `payload.*` output mappings that allowlist extracted fields and decision responses for later RPA operations.
- Durable run/step/attempt evidence, stable idempotency keys, optimistic PostgreSQL leases, stale-lease recovery, cancellation, dead letters, and deliberate replay.
- Per-worker, per-client, and per-destination concurrency plus an isolated `actions` workload outside listener and document hot paths.
- Exact HTTPS host allowlists, execution-time secret references, disabled redirects, recursive credential filtering, and loop prevention.

### Operations and integration surfaces

- FastAPI REST API and synchronous/asynchronous Python SDKs.
- Installable Bridge Control PWA for setup and operations.
- OpenRPA/OpenIAP robot job contract.
- APISIX key authentication, throttling, request IDs, metrics, and tracing.
- OpenTelemetry traces, metrics, and optional logs.
- Health/readiness, listener/authentication health, synthetic checks, alerts, and HA deployment examples.
- Optional Temporal durable rollout orchestration.

## 3. Setup

### Prerequisites

- Python 3.11 or later.
- PostgreSQL and NATS JetStream for a real deployment.
- Chromium installed through Playwright for browser adapters.
- Node.js 20+ only when rebuilding the PWA; the Python package already contains its compiled assets.
- Temporal Server only when `temporal.enabled` is true.
- Document extras and model services only when document intelligence is enabled. LibreOffice Writer is required for DOC and fixed-layout Word conversion and is included in `Dockerfile.documents`.

### Local source installation

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
playwright install chromium
legacy-bridge demo
pytest
```

For Temporal development and tests:

```bash
pip install -e '.[dev,temporal]'
```

### Container smoke deployment

```bash
docker compose up --build
```

This starts PostgreSQL, JetStream, the bridge, APISIX, OpenTelemetry Collector, Prometheus, and exporters with simulated business systems. It validates deployment wiring, not a production Salesforce connection.

Open:

- Console: `http://127.0.0.1:9080/console/`
- API: `http://127.0.0.1:9080/api/v1`
- Prometheus: `http://127.0.0.1:9090`

The local key is `local-development-key`. Replace every local key, password, DSN, and placeholder before a shared deployment. Never expose the APISIX Admin API publicly.

### Guided PWA setup

1. Open `/console/` and enter the bridge URL and a dedicated operator API key.
2. In **Setup**, register two or more platforms.
3. Select each source connector: UI polling or transactional outbox.
4. Select each target connector: Playwright workflow or OpenRPA durable job.
5. Define route names, event types, source/target platforms, operations, and allowed fields.
6. Validate the configuration through the authenticated API and download the YAML.
7. Review all generated selectors and mappings. They are starting points, not discovered UI metadata.
8. Put referenced credentials and DSNs in a secrets manager; do not paste production secrets into workflow steps.
9. Apply the file through your normal controlled deployment and restart process.

The PWA does not mutate a running process or persist the setup payload. Configuration activation intentionally requires validation, migration, and a controlled restart. The browser key is held in memory, not local storage. Static console files are public; every `/api/v1` operation remains authenticated.

To rebuild:

```bash
cd pwa
npm ci
npm run build
rm -rf ../src/legacy_bridge/console
cp -R dist ../src/legacy_bridge/console
```

The built console uses a network-only navigation strategy. Its service worker caches static assets, not API responses or HTML navigations. It can be installed on a desktop or added to a mobile home screen.

### v3 operations workspaces

The console's **Control plane** navigation exposes each operating stage separately. A clearly labeled demonstration mode exercises the interface without changing production records.

- **Preflight:** run typed checks for active source/target connectors, required secret references, store writes, JetStream, and enabled subsystems. Online checks are optional, bounded, and restricted to exact `preflight.allowed_hosts` entries.
- **Route designer:** inspect source/event/target flow, edit declarative field mappings, preview a real sample payload, and propose a configuration change. Supported transforms are `direct`, `trim`, `lower`, `upper`, `string`, `integer`, `number`, `boolean`, `iso_date`, `constant`, `lookup`, and `coalesce`. There is no `eval` or connector-submitted Python.
- **Workflow studio:** retrieve replay counts, missing-locator/fallback diagnostics, and indexed step evidence. Editing creates a new immutable draft and recording session; it never modifies the active version. Accepted selector suggestions also create drafts and still require replay, approval, canary, and activation.
- **Human inbox:** assign, resolve, or cancel durable authentication, selector, conflict, document, and business tasks. Dead-letter creation automatically classifies and registers applicable tasks. Record a meaningful resolution and correct the underlying cause before replay.
- **Live operations:** read historical events or connect the authenticated SSE stream. The browser uses `fetch` with API-key/bearer headers or the signed session cookie; credentials are never put in the URL. Sequence numbers support resume and `Last-Event-ID`. This feed is observational, not the exact accounting source.
- **Notifications:** create deduplicated event-pattern rules and inspect delivery attempts. Webhook, Slack, and Teams destinations require HTTPS and exact `notifications.allowed_webhook_hosts` matching. SMTP uses STARTTLS on the configured host/port. Secret environment references are stored instead of secret values.
- **Connector catalog:** register semantic-versioned `api_version: v1` manifests with `module:Class` entry-point metadata, capabilities, isolation, and secret references. This endpoint only stores metadata. Install and review connector code through the normal package/supply-chain process; it is never imported by registration.
- **Capture setup:** generate starting configuration for outbox, Debezium CDC, keyset database polling, file drops, and adaptive Playwright polling. Validate the complete configuration and test the listener against staging before deployment.
- **Reconciliation:** run a bounded comparison for one route. `source_wins` publishes a correction toward the target; `target_wins` uses the matching reverse route and its event type/target; `merge` publishes explicitly supplied merged fields; `ignore` records a decision without publication.
- **Sessions & secrets:** register a platform/worker-pool binding, credential reference, storage-state reference, and optional sticky worker. Mark healthy only after attended recovery and connectivity verification. Quarantine or revoke compromised state immediately.
- **Promotion:** submit typed configuration without embedded secrets. The service computes a SHA-256 digest and atomic owner-only artifact. A different approver must approve the creator's change; production activation additionally requires `promotion.allow_production: true`. Optional Git commits use the configured repository/branch. Activation does not restart workloads.
- **Document intelligence:** submit PDF/DOCX/DOC files, inspect durable jobs, correct only affected fields with evidence, retrieve secure originals/previews, and approve or reject publication. Create immutable canonical-schema and client-profile drafts; a different approver activates them. Alias suggestions create drafts rather than changing production mappings. Low-confidence or invalid results are held, and approved result event IDs are deterministic per review. **Training Studio** adds visual canonical-field editing, representative sample upload, expected/absent annotation, alias decisions, draft generation, held-out scoring, and regression comparison.
- **Event actions:** design and separately approve business-action rules, dry-run event matching, inspect allowlisted execution context, and monitor every step/attempt. Approve sensitive steps, cancel unfinished work, and replay terminal failures with a new idempotency scope. This workspace is for durable business actions; the Notifications workspace remains for deduplicated operational alerts.
- **Robot adapters:** inspect registered robot targets and use the isolated vendor worker. UiPath and Automation Anywhere jobs complete only after verified `target_record_id` output. OpenRPA recordings remain OpenRPA-native. Desktop, virtual-application, mainframe, and packaged-application workers share the same authenticated claim/complete contract.

### Document intelligence rollout

1. Build representative training and disjoint held-out evaluation sets for each client/document type. Include native and scanned pages, mixed PDFs, Word tables, embedded images, inconsistent labels, expected canonical values, and legitimate absent fields.
2. Create a canonical schema from `examples/document_schema.json`, then create client aliases/date formats/approved examples from `examples/document_profile.json`, or use Training Studio's visual canonical-field editor. Unknown canonical fields in a profile are rejected.
3. Upload representative samples with exact schema/profile versions. Extraction runs through the production pipeline but does not publish business events. Review each field's value, source label, excerpt, page, method, and confidence.
4. Confirm expected values and accept/reject alias suggestions. Mark a field absent only when its absence is correct; expected-value and absent decisions for the same field are mutually exclusive. Build a new immutable profile draft from the reviewed sample. This adds accepted aliases and a bounded example but never activates it.
5. Evaluate the candidate against ready, annotated **evaluation-split** samples only. Every sample and both policies must share the same client/document type. The evaluator reprocesses each original under the candidate rather than reusing stale extracted values.
6. Review per-field accuracy, exact-document matching, required-field completion, validation-pass rate, human-review rate, and regressions. A regression baseline must use the same schema and sample set. Do not activate solely because a model returns high confidence; also measure OCR recall, latency, and resource cost.
7. Have a different approver activate the exact draft versions. Execution never selects drafts, even when they are newer than the active version.
8. Submit production documents through the console or `submit_document()` and retain the returned job ID. For RPA that needs extracted values, stop the capture workflow after intake and invoke commit from the validated `document.analyzed` route.
9. Review only affected fields. Save corrections to rerun every deterministic rule, then approve. If a source label is reusable, suggest an alias and have a different approver activate the resulting profile draft after held-out evaluation.
10. Roll out by client cohort and retain prior active policy versions for controlled rollback. Activation retires the previous active revision of that policy ID, not historical audit records.

The API and document workers must share one encrypted ReadWriteMany documents volume. Without it, one API replica can store a reference that another replica or worker cannot resolve. Back up and restore the repository together with PostgreSQL control records and JetStream; a control record without its referenced content is not a complete restore.

Align raw document and encoded request limits. Base64 requires approximately `4 * ceil(bytes / 3)` plus JSON overhead. The example uses 45 MiB raw documents, a 64 MiB FastAPI/APISIX cap, and expects ingress to allow the same bounded request size. Reference-only intake avoids encoded content entirely.

`worker_concurrency` controls jobs per process; separate native/OCR/VLM/conversion semaphores prevent one engine class from exhausting every slot. `per_client_concurrency` is also per process. Size total capacity by multiplying configured limits by replica count, then load-test model and LibreOffice memory high-water marks. `job_timeout_seconds` includes the full operation, while `word_conversion_timeout_seconds` bounds the isolated conversion subprocess.

### Event action rollout and recovery

1. Set `actions.enabled: true`, configure bounded dispatcher/concurrency/retry/response-size settings, and list every exact HTTPS destination and OAuth token host in `actions.allowed_hosts`. Keep actions disabled until rules, egress, secrets, and destination deduplication have been tested.
2. Provision SMTP/STARTTLS credentials, secret destination URLs, `env:NAME` header secrets, and OAuth2 client credentials in the action workers' secrets manager. Never persist them in rule JSON, event payloads, or URLs.
3. Create a draft from `examples/action_rule.json` through the PWA or `save_action_rule()`; use `examples/healthcare_decision_rule.json` for PDF → rules-service → RPA chains. Use restrictive event patterns/conditions and the smallest dotted-path payload allowlist. Raw content and common credential keys are recursively excluded. A decision service must declare an explicit request payload; it never receives the whole run context by default.
4. Choose `sequential` for dependencies or `parallel` for independent side effects. Document-analysis and decision-service state producers require sequential mode. With sequential `stop_on_failure`, transient retries preserve downstream pending steps; permanent failure skips them. Mark sensitive steps `approval_required` and retain creator/approver separation. Configure typed output mappings atomically; numeric day calculations should have explicit minimum/maximum bounds.
5. Dry-run matching before activation. A different approver activates the exact rule version. For standalone document automation needing canonical fields, match `document.analyzed`; operational `document.approved` events do not carry mapped fields. For an inline chain, match the originating record event and provide its document reference plus customer/document policy identifiers; `document_analysis` does not publish a second event.
6. Run `legacy-bridge run --config ... --workload actions` as an isolated pool, or apply `deploy/action-workers.yaml`. Background dispatch is not started by listener/document/API workloads. Multiple action replicas use revision-checked PostgreSQL leases; expired leases are recoverable. Inline `document_analysis` also requires `documents.enabled: true`, the document-capable action image, and the same encrypted ReadWriteMany documents volume used by API/document workers. Size action pools for OCR/VLM/Word conversion as well as HTTP/RPA work.
7. Inspect run and step state, attempts, HTTP status, and redacted response evidence. Timeouts/network errors, 408/425/429, and 5xx retry with bounded exponential backoff. Other 4xx and validation/configuration failures dead-letter without blind retry.
8. Correct the destination/configuration root cause before replay. Only failed, dead-lettered, or cancelled runs can replay. Cancellation skips unfinished steps; replay creates a new run and a new idempotency scope rather than rewriting history.

Action delivery is at least once. The original rule version/event identity determines the run key and each step has a stable `Idempotency-Key`; a receiving API must persist and deduplicate it. A crash after the remote commit but before the attempt is saved can repeat the call. Deliberate replay uses a new key scope, so receivers must also apply business-level replay review. Do not claim exactly-once email, UI, or external-system effects.

Route/robot steps invoke an existing registered adapter directly with `_bridge_action_depth: 1`, avoiding recursive publication. Observation/enqueueing is scheduled away from publisher latency, and dispatch occurs in the action pool. Event-action records belong in the same PostgreSQL backup/restore and retention procedures as other control-plane state.

For decision services, the JSON object must contain the configured string decision path. Allowed outcomes map only declared outputs and continue. Review outcomes hold before output mapping and RPA; after separate approval, the service is called again with the same idempotency key and must still return an allowed/review outcome. Rejected or unknown outcomes dead-letter permanently. Review-required document extraction registers a document review and stops before the service call. Correct and approve the document through the normal document review process or correct policy/input before deliberately replaying the action run. Successful upstream steps are reused on ordinary retries; deliberate replay creates a new run and re-executes them.

The bridge does not own healthcare duration rules. The external service must authenticate the request, validate episode/customer association, calculate from its versioned rule set, deduplicate stable idempotency keys, and return bounded JSON. Use minimum `0` and a clinically approved maximum for integer `days`; never map raw response objects or unreviewed low-confidence extraction into the RPA payload.

### OIDC, RBAC, and CSRF

API-key compatibility uses `access.api_key_role` (default `admin`). For browser and bearer authentication, configure the provider's exact issuer and JWKS URLs and map its role claim to one or more of `viewer`, `operator`, `developer`, `approver`, and `admin`:

```yaml
access:
  api_key_role: operator
  oidc:
    enabled: true
    issuer: https://identity.example.com/realms/bridge
    client_id: legacy-event-bridge
    audience: legacy-event-bridge
    jwks_url: https://identity.example.com/realms/bridge/protocol/openid-connect/certs
    authorization_endpoint: https://identity.example.com/realms/bridge/protocol/openid-connect/auth
    token_endpoint: https://identity.example.com/realms/bridge/protocol/openid-connect/token
    redirect_url: https://bridge.example.com/api/v1/auth/oidc/callback
    client_secret_env: BRIDGE_OIDC_CLIENT_SECRET  # optional for a public PKCE client
    session_secret_env: BRIDGE_OIDC_SESSION_SECRET
    role_claim: roles
    scopes: openid profile email
    session_hours: 8
    cookie_secure: true
```

Set a high-entropy `BRIDGE_OIDC_SESSION_SECRET`. Login uses Authorization Code + PKCE, state, nonce, and single-use callback state. Bearer validation accepts only RS256, PS256, or ES256 and requires expiration, issued-at, subject, and issuer claims. The console session is signed HS256, HttpOnly, Strict SameSite, and Secure by default. Cookie-authenticated mutations require `X-CSRF-Token`; `/api/v1/auth/me` returns the token for the in-memory browser client. Logout clears the session cookie.

RBAC is enforced by FastAPI, not hidden buttons. Viewers read operational data; operators recover events/tasks, manage training samples/evaluations, dispatch/cancel/replay action runs, and manage notifications/sessions; developers change workflows/setup/catalog/promotion and action-rule drafts; approvers approve and activate governed changes and release sensitive action steps; admins bypass role restrictions. Keep API-key admin credentials out of ordinary browser sessions when using finer-grained OIDC roles.

### Notifications and secret providers

Enable notification dispatch and configure exact outbound hosts. Notifications are deduplicated operational alerts; use **Event actions** instead when the side effect is a business operation requiring chained steps, sensitive approval, stable per-step idempotency, or explicit replay.

```yaml
notifications:
  enabled: true
  allowed_webhook_hosts: [hooks.slack.com, ops.example.com]
  dispatch_interval_seconds: 2
  max_attempts: 5
  smtp_host: smtp.example.com
  smtp_port: 587
  smtp_username_env: BRIDGE_SMTP_USERNAME
  smtp_password_env: BRIDGE_SMTP_PASSWORD
  from_address: bridge@example.com
```

Session records accept `environment`, `kubernetes`, `vault`, or `openbao` references. Configure `sessions.vault_address` and `sessions.vault_token_env` for Vault/OpenBao, or mount Kubernetes secrets beneath `sessions.kubernetes_secret_root`. Local state is confined to `sessions.state_root`, atomically persisted with owner-only permissions. Never place storage-state JSON, passwords, tokens, or webhook secrets in configuration changes or connector manifests.

### CDC and other capture modes

For Debezium, register the source with `mode: cdc`, an explicit `record_id_field`, normal `event_type`, and optional `delete_event_type`. Configure an authenticated HTTP sink using `examples/debezium-http-sink.json`:

```yaml
sources:
  custom_app:
    mode: cdc
    event_type: record.changed
    delete_event_type: record.deleted
    record_id_field: id
```

The native `/api/v1/cdc/custom_app` endpoint understands the Debezium `payload`, `before`, `after`, `op`, and `source` envelope. It derives deterministic identity from source, record ID, version metadata, and operation. Deletes are rejected unless `delete_event_type` and an accepting route are configured. This endpoint should be used instead of posting an untranslated envelope to `/api/v1/events`.

Database polling uses identifier-whitelisted tables/columns and `(version, record_id)` keyset checkpoints. Raw database version values are retained for subsequent comparisons. File-drop polling accepts confined JSON/JSONL objects with stable identity/version, returns bounded batches, re-reads unacknowledged records, and moves a file only after all its records are acknowledged. Platform-level `poll_interval_seconds`, `adaptive_polling`, `max_poll_interval_seconds`, and `polling_jitter_seconds` control empty/failure backoff independently per platform.

### Commercial robots and desktop/mainframe workers

Set a target mode to `openrpa`, `uipath`, `automation_anywhere`, `desktop`, or `mainframe`. All use the durable job table and `/api/v1/openrpa/jobs/claim` plus `/complete` API; the SDK aliases are `claim_robot_job` and `complete_robot_job`. Keep workers in isolated process/container pools and supply credentials only through their own environment.

`examples/robots/vendor_worker.py` dispatches to concrete UiPath Orchestrator `StartJobs` or Automation Anywhere Control Room `/v3/automations/deploy` clients, polls bounded terminal states, requires verified target output, and reports retry/failure without fabricating a receipt. Run it with `python examples/robots/vendor_worker.py` after setting the documented environment variables. Mocked contract tests are included, but real tenant, release/bot IDs, folder permissions, output arguments, network policy, and vendor versions must be validated in the target environment.

### Validate and migrate

```bash
legacy-bridge validate --config config/production.yaml
legacy-bridge migrate --config config/production.yaml
legacy-bridge run --config config/production.yaml --workload api
legacy-bridge run --config config/production.yaml --workload listeners --platform salesforce
legacy-bridge run --config config/production.yaml --workload listeners --platform custom_app
```

Run separate listener deployments/processes for strict machine-level isolation. `worker_pool` alone is deployment metadata, not an isolation boundary.

## 4. Legacy authentication and continuous connectivity

### Authentication sequence

Each Playwright connector can define `browser.authentication`:

- `check_url`: a page that represents the authenticated application.
- `authenticated_selector` and optional fallbacks: evidence that the session is valid.
- `login_steps`: the supported browser actions used when the probe fails.
- `check_timeout_ms`: the bounded health probe timeout.

For each new browser context, the adapter:

1. Loads the configured browser storage state when present.
2. Opens `check_url`.
3. Looks for authenticated evidence before replaying login.
4. Runs login steps only if the existing session is not accepted.
5. Saves browser state atomically with owner-only permissions after successful use.

Credentials are rendered from environment references such as `{{ env.SALESFORCE_USERNAME }}`. Use dedicated least-privilege integration accounts. Production secrets belong in a secrets manager, not YAML, Git, logs, screenshots, telemetry, or workflow payloads.

### Connectivity maintenance

There is no infallible permanent browser connection. Connectivity is continuously re-established and verified through:

- Session reuse and authenticated probes.
- Bounded polling and request timeouts.
- Listener heartbeats and authentication/readiness signals.
- JetStream redelivery and PostgreSQL retry state.
- Per-platform circuit opening after repeated infrastructure failures.
- A single half-open recovery probe after the recovery interval.
- Controlled operator reset only after the underlying system is healthy.

An outbox source retains committed changes during an outage. UI polling can miss a transient state that appears and disappears between polls; prefer stable versions and periodic reconciliation. Permanent validation, mapping, selector, or business failures prove the UI was reachable and do not count as platform outages.

MFA and CAPTCHA are never bypassed. When a challenge invalidates unattended login, stop the affected connector and use an approved attended recovery procedure to establish a fresh session state. Protect that state file as a credential and apply the legacy system's session-retention policy.

## 5. How OpenRPA recordings and workflows execute

OpenRPA workflows remain **OpenRPA-native**. The bridge does not translate an OpenRPA recording into a Playwright workflow.

Execution path:

1. A route targets a platform whose target mode is `openrpa`.
2. The target adapter creates a deterministic, durable PostgreSQL `RPAJob` derived from the event ID and operation.
3. An authenticated robot claims a job using its robot ID, target system, and lease through `/api/v1/openrpa/jobs/claim`.
4. The OpenRPA/OpenIAP robot runs its own recorded workflow using `job.operation` and the route-filtered `job.event.payload`.
5. The robot reports `successful`, `retry`, or `failed` to the completion endpoint.
6. A successful result must include a verified target record ID and target version. `retry` requires an error; `failed` requires an error.
7. The bridge records the result, releases/completes the job, updates mappings/audit/ledger state, and retains retry/dead-letter authority.
8. The adapter polls the durable job until completion or its configured timeout.

The Playwright recording registry and Codegen importer are separate. Record a Playwright workflow in the PWA only for Playwright targets. Manage OpenRPA recordings in OpenRPA/OpenIAP, then bind the robot's implementation to the bridge operation name. Do not put unfiltered business payloads or credentials into robot logs.

## 6. Temporal: where it adds value

Temporal is useful for durable timers, human-waiting processes, and long-running operational coordination. It is intentionally **not** on the per-event delivery path.

Implemented scope:

- `GovernedRolloutWorkflow` first checks that a workflow is replay-validated.
- It waits durably for a human approval signal, up to the configured approval timeout.
- Approval still uses the existing workflow store and requires an actor; Temporal cannot approve on its own.
- Activities promote the approved version to canary, wait for the configured observation period, and activate it.
- Temporal execution IDs are deterministic per workflow version.
- Only workflow IDs, actor names, timeouts, and execution status cross the Temporal boundary. Event payloads and legacy credentials do not.

NATS remains the event bus. PostgreSQL remains the workflow, ledger, circuit, and delivery-state authority. Existing API canary/activate operations remain available when Temporal is disabled.

### Enable Temporal

Install the extra and configure:

```yaml
temporal:
  enabled: true
  address: temporal:7233
  namespace: default
  task_queue: legacy-bridge-governance
```

Run at least one worker:

```bash
pip install '.[temporal]'
legacy-bridge temporal-worker --config config/production.yaml
```

Or use the Compose override:

```bash
docker compose -f docker-compose.yml -f docker-compose.temporal.yml up --build
```

Start a rollout from the validated workflow inspector or SDK. Then approve it through the normal approval action. The API signals the waiting Temporal execution. If signaling fails, the approval remains valid and the response contains an orchestration warning; inspect Temporal and start/reconcile the rollout rather than revoking valid evidence automatically.

## 7. Operating and recovery procedures

### UI change

1. Review failure evidence and screenshots without exposing sensitive values.
2. Create a new recording or import corrected Playwright Codegen.
3. Use semantic locators and ordered fallbacks where appropriate.
4. Replay the exact version in an isolated target.
5. Record evidence, obtain human approval, canary, activate, or roll back.

### Legacy outage

1. Inspect circuit state and last infrastructure error.
2. Restore the legacy service or attended authentication session.
3. Allow the half-open probe to verify recovery.
4. Reset a circuit manually only when necessary.
5. Inspect event history and replay dead letters after correcting the cause.

### Recovery replay

Bulk replay has a 1–500 item bound, a configurable rate up to 100 events/second, and stops at the first publication error. Delivery remains at-least-once; replay does not bypass target idempotency. Use the exact event-count API for accounting, not Prometheus totals.

### Document failure and review recovery

- `queued`/`processing`: inspect queue age and worker health; do not submit duplicates solely because OCR/VLM latency is high.
- `review_required`: open the linked review, inspect source evidence and validation findings, correct affected fields, and rerun validation before approval. No result event is published while held.
- `failed`: inspect the bounded error and attempts. Transient acquisition/model failures follow normal retry policy; invalid policy references and unsafe/unsupported inputs are permanent validation failures.
- `dead_letter`: correct the root cause, then submit a new event using `submit_document_reference()` with the existing SHA-256 reference when the original remains valid. This creates a new deterministic job for the new event; it does not erase the prior failure history.
- `rejected`: retain the rejection resolution and unpublished result. Submit a new intake event only after the business owner supplies an acceptable document.

Original and preview content endpoints require viewer access and return `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`. Do not copy repository files into public static storage. Document text, extracted values, credentials, event IDs, and record IDs must stay out of telemetry/Prometheus labels and ordinary logs.

### Event action recovery

- `queued`: verify an `actions` worker is running and that its `available_at` time is due. Manual dispatch is an operator action, not a substitute for worker availability.
- `running`: inspect lease owner/expiry and attempt evidence. A live lease blocks other dispatchers; an expired lease is recoverable after worker failure.
- `awaiting_approval`: verify the rule creator and assign a different approver. Approval releases only the held steps and records the approver. For dynamic decision review, the decision service is revalidated with the same idempotency key before outputs or RPA continue.
- `retry_wait`: inspect the classified transient error, attempt budget, and next attempt. Later sequential steps remain pending; do not replay a run that is already making progress.
- `dead_letter`/`failed`: correct permanent data, credentials, policy, or destination issues. For document review failures, resolve the registered document review or correct the source/policy; rejected/unknown decisions and invalid days must be resolved with the business owner/service, not bypassed. Confirm receiver-side idempotency before replay, then use the operator replay action to create a new idempotency scope.
- `cancelled`: retained as terminal history. Replay only when the business owner explicitly wants a fresh execution attempt.

Do not put payload values, destination secrets, event IDs, or record IDs into telemetry labels. Response excerpts are bounded/redacted evidence, not a general-purpose payload archive.

## 8. Production acceptance checklist

- Run real PostgreSQL, JetStream, APISIX, collector, and alert tests in staging.
- Exercise actual legacy systems with least-privilege accounts and attended MFA recovery.
- Run production OpenRPA robots against durable jobs and verified completion.
- Validate real PDF/DOCX/DOC model inference, page-selective OCR, LibreOffice isolation, policy governance, job deadlines, shared-volume failover, retention, and sensitive-data handling.
- Run per-client document evaluation and verify that review-required results never publish, blocking corrections fail approval, and alias drafts require separate activation.
- Verify Training Studio held-out metrics, absent-field decisions, compatible baselines, no training-event publication, and secure sample retrieval.
- Test action-rule approval, dry-run allowlists, HTTPS/host rejection, OAuth2/SMTP secrets, sequential and parallel behavior, sensitive approval, timeout/permanent-failure classification, stable receiver idempotency, stale leases, cancellation, and replay.
- Run a real PDF → canonical extraction → healthcare rules → typed days → RPA test for each client policy. Prove review-required extraction blocks the service/RPA, dynamic review requires separate approval, rejected/unknown decisions stop, unmapped response fields stay out of context, and RPA retries reuse completed document/decision outputs.
- Fail one action-worker pod during an external call and verify at-least-once recovery without duplicate ownership; prove the destination deduplicates the step idempotency key.
- Verify API/worker repository restore together with PostgreSQL and JetStream; test encoded-intake limits through ingress, APISIX, and FastAPI.
- Test Temporal worker failover, approval timeout, canary delay, and API restart behavior.
- Test browser-state encryption, backup, restoration, and revocation.
- Verify backup/restore for PostgreSQL and JetStream and rehearse reconciliation.
- Replace all placeholder images, organizations, keys, routes, and secrets.
- Confirm no payloads, secrets, event IDs, or record IDs appear in telemetry labels.
