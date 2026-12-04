# High-availability deployment

These manifests separate the revenue-critical listener pool from public API traffic and document-intelligence workloads. APISIX and the OpenTelemetry Collector are also independent two-replica deployments. Replace image names, supply environment-specific configuration and secrets, and test the manifests in a staging cluster before production use.

## Required production infrastructure

- At least two listener, API, APISIX, and collector pods in different failure domains. The supplied topology spread requires zone labels; relax that constraint only if the cluster has one zone.
- A three-node NATS JetStream cluster spanning failure domains. Set `bus.replicas: 3` before creating the stream and verify the resulting stream and consumer replica configuration.
- Highly available PostgreSQL with synchronous replication for bridge state, automated failover, point-in-time recovery, and tested restore procedures. A single PostgreSQL container is not HA.
- Private networking and TLS for NATS, PostgreSQL, the VLM endpoint, telemetry backends, and legacy systems.
- A Prometheus-compatible monitoring system, durable trace/log backends, and an alert destination staffed for critical authentication/listener alerts.
- One encrypted ReadWriteMany `legacy-bridge-documents` volume (or an adapted object-store implementation), mounted at `/app/artifacts/documents` by both API and document-worker pods. All replicas must address the same repository so any API pod can retrieve an original or preview after another pod accepted it. Include document originals, generated previews/results, and repository references in backup, restore, retention, and failover drills. Prefetch and test document-model artifacts.
- Optional: an HA Temporal Server reachable by the API and `temporal-worker` deployments when durable governed rollouts are enabled. Temporal is not required for event delivery, workflow approval, or direct canary/activation.
- Optional when `actions.enabled: true`: a separate action-worker Deployment with controlled egress to exact HTTPS hosts and all referenced SMTP/OAuth2/destination secrets. Inline document analysis requires the document-capable action image and the shared documents PVC. External receivers must implement idempotency-key deduplication; action delivery is at least once.

## Availability objectives

Absolute 100% availability is not a supportable guarantee. Set explicit objectives with the business owner, for example:

- Listener and public API service availability: 99.95% monthly.
- No acknowledged event loss: RPO 0 for the replicated event/state layer.
- Listener recovery after a pod/node failure: RTO 60 seconds.
- Document processing backlog recovery: a separate, less restrictive SLO.

These are example targets, not measured properties of this repository. Conduct failover, overload, gateway-timeout, telemetry-export-failure, and load tests before accepting them.

## Configuration and secrets

Start from `config/production.example.yaml`. Ensure that:

- `api.enabled: true` and `api.port: 8081`.
- `telemetry.enabled: true` and `telemetry.otlp_endpoint: http://otel-collector:4318`.
- Listener and document selectors, credentials, and model settings match the target environment.
- Every legacy platform has an explicit worker pool, concurrency limit, and circuit-breaker policy. Use separate `--platform` selectors/Deployments for isolation; concurrency is per process, not a global quota.
- Keep `api.allow_workflow_replay: false` on the public production API and run exact-version workflow validation in an isolated environment.
- The application key in `BRIDGE_API_KEY` exactly matches the gateway consumer key used by SDKs and robots.
- The API and document workers use the same `documents.repository_dir` on the shared volume. Confirm volume encryption, access modes, capacity, backup, and restore before enabling intake.
- Request limits are aligned across the public ingress/load balancer, APISIX `client_max_body_size`, and FastAPI `api.max_request_bytes`. Base64 adds roughly one third plus JSON overhead: the example permits 45 MiB originals (`documents.max_file_bytes: 47185920`) inside 64 MiB requests. Lower every layer consistently if the deployment uses a smaller document limit.
- If business actions are enabled, `actions.allowed_hosts` contains only exact required HTTPS hostnames, including decision and OAuth2 token hosts. Set `actions.max_response_bytes` to the largest approved decision payload. Provision referenced secrets only to action workers, configure network-policy egress, and size `worker_concurrency`, per-client/per-destination limits, attempt budgets, and leases against downstream capacity. For inline document analysis, enable documents in the action runtime and mount the same ReadWriteMany documents PVC used by API/document workers.

Create the application configuration and secret using the organization's secret-management workflow. A minimal direct Kubernetes example is:

```bash
kubectl create configmap legacy-bridge-config \
  --from-file=production.yaml=config/production.yaml

kubectl create secret generic legacy-bridge-secrets \
  --from-literal=BRIDGE_API_KEY='REPLACE_WITH_A_LONG_RANDOM_KEY'
```

Add every other environment variable required by the expanded production configuration to that secret. Do not commit the rendered configuration, secret, `.env`, passwords, or browser state. Use external-secrets integration or another secrets manager rather than shell literals where available.

APISIX needs one non-secret ConfigMap and one Secret because `apisix.yaml` contains consumer credentials:

```bash
kubectl create configmap legacy-bridge-apisix-config \
  --from-file=config.yaml=gateway/apisix/config.yaml

# First replace every local-development-key in a private copy of this file.
kubectl create secret generic legacy-bridge-apisix-routes \
  --from-file=apisix.yaml=/secure/path/apisix.yaml
```

The example gateway consumers intentionally share the local placeholder so application-layer verification works out of the box in Compose. If consumers receive distinct keys, extend application key verification accordingly; otherwise provision the same current integration key at both layers. Rotate both layers together and test rollback before rotation.

## Kubernetes startup order

1. Provision HA PostgreSQL and the NATS cluster.
2. Create the application configuration/secrets and the APISIX ConfigMap/Secret.
3. Run validation and all migrations as a one-off job:

   ```bash
   legacy-bridge validate --config /config/production.yaml
   legacy-bridge migrate --config /config/production.yaml
   ```

4. Apply the collector and API, then wait for readiness:

   ```bash
   kubectl apply -f deploy/otel-collector.yaml
   kubectl apply -f deploy/api.yaml
   ```

5. Apply APISIX and verify an authenticated route-discovery call through the gateway:

   ```bash
   kubectl apply -f deploy/apisix.yaml
   ```

6. Apply `listeners.yaml` and wait for both replicas to become ready.
7. Apply `document-workers.yaml` after models and shared document storage are ready.
8. If actions are enabled, apply `action-workers.yaml`; otherwise keep it absent. Background action dispatch runs only in this workload (or the local `all` workload), not in listener/document/API pods. The supplied action Deployment uses the `-documents` image and `legacy-bridge-documents` PVC so inline analysis resolves the same content-addressed references as the other workloads.
9. Enable synthetic transactions and alerts, then test pod deletion, node loss, NATS failover, PostgreSQL failover, gateway rollout, collector loss, robot/action-lease recovery, and legacy-session expiry.
10. Test each platform's open/half-open/closed circuit transitions under load, verify that open-circuit deferrals do not exhaust delivery attempts, and check exact ledger counts against a known event batch.
11. Exercise workflow draft → replay validation → approval → canary → activation and rollback using non-revenue records before allowing a new UI version near production traffic.
12. If `temporal.enabled: true`, provision Temporal first, apply `deploy/temporal-worker.yaml`, verify its readiness, and run one rollout through approval, the durable canary timer, and activation. Keep Temporal disabled and omit this Deployment when direct governed transitions are sufficient.

All supplied workload Deployments use rolling updates with `maxUnavailable: 0` and PodDisruptionBudgets. A PDB does not make a single-node or single-database deployment highly available.

## Bridge Control acceptance

The API image serves the compiled PWA at `/console/`; APISIX exposes those static assets without authentication while every `/api/v1` operation still requires `key-auth`. Through the HTTPS gateway hostname, verify standalone installation, reload/offline shell behavior, guided setup validation and YAML download, workflow governance, exact event lookup, and bounded recovery. Confirm that HTML navigations and API responses are not served from stale caches and that the browser contains no persisted API key. Setup export creates a reviewed configuration artifact; it does not mutate a running deployment.

For document intelligence, submit real PDF, DOCX, and DOC samples through the workspace and SDK. Verify durable job transitions, active-only schema/profile resolution, page-selective OCR where applicable, field evidence, deterministic validation, and secure original/preview retrieval from every API replica. Hold a low-confidence or invalid result, correct only the affected fields, and prove that no result is published before approval. Confirm that alias suggestions create a new draft client profile, require a separate approver, and do not alter the active version. Exercise the RPA capture → asynchronous document job → review/validation → commit path with a non-production record, including rejection and retry through a new reference-only event.

For Training Studio, upload representative training and disjoint evaluation samples, confirm expected values and absent fields, accept/reject aliases, and build a draft profile. Verify that training/evaluation publishes no business events, held-out scoring reprocesses originals under the candidate, incompatible clients/document types/baselines are rejected, all five summary metrics render, and a separate approver controls activation. Test secure sample-content retrieval through every API replica.

For Event actions, dry-run matching and payload allowlists before activation. Exercise email, webhook/OAuth2, route, robot, document-analysis, and decision-service steps as applicable; typed output/range validation, decision review, sequential retry/permanent failure, parallel execution, approval separation, concurrency bounds, dead letters, cancellation, and replay. Kill one action worker after a test receiver commits but before acknowledgement and verify lease recovery plus receiver-side `Idempotency-Key` deduplication. Confirm listener/document/API pods do not run background action dispatch.

## Gateway exposure

`legacy-bridge-api` is a ClusterIP-only service on port 8081. APISIX reaches it by the DNS name `legacy-bridge-api`; do not publish the API directly.

`legacy-bridge-apisix` exposes ports 9080 and 9091 inside the cluster. Put only port 9080 behind an HTTPS ingress or load balancer with an exact public hostname and appropriate timeouts. Set its request-size limit together with APISIX and FastAPI as described above; otherwise encoded document intake can pass one layer and fail at the next. Restrict port 9091 to the monitoring network. Do not expose an APISIX Admin API publicly; these manifests use standalone/data-plane YAML and do not require one.

APISIX authenticates and throttles each consumer, then forwards the API key for independent application verification. Gateway acceptance is not UI completion: clients must use the event-status endpoint or their own reconciliation process.

## Telemetry and monitoring

The collector Deployment exposes:

- `4318`: OTLP/HTTP input for APISIX and bridge workloads.
- `8888`: collector-internal Prometheus metrics.
- `8889`: application metrics received over OTLP and exported in Prometheus format.
- `13133`: health checks, used by Kubernetes probes but not published by the Service.

Use `examples/prometheus-kubernetes.yml` as a starting point for pod discovery. Add ServiceMonitors or scrape jobs for the actual NATS and PostgreSQL installations. Retain direct bridge `/metrics` scraping on port 8080: it preserves the existing revenue-health metrics even if OTLP export fails.

The supplied collector's `debug` trace/log exporter is for local diagnosis, not durable production storage. Before production:

1. Replace or augment `debug` with authenticated TLS exporters for the selected trace and log backends.
2. Size collector memory, CPU, batching, queues, and persistent retry storage for measured traffic.
3. Alert on collector refusal/queue/export metrics and Prometheus scrape failures.
4. Select a trace sampling ratio from traffic volume and incident-diagnosis needs.
5. Verify that telemetry cardinality and log verbosity remain bounded. Do not add event payloads or credentials to telemetry.

## Revenue-critical operating rules

1. Never colocate OCR, VLM, Docling, or business-action delivery processes with listener pods.
2. Never perform a listener deployment with `maxUnavailable > 0`.
3. Alert on listener health, authentication, dead letters, queue age, API/gateway failures, and end-to-end synthetic transaction failure.
4. Keep event payloads small. Store original PDF/DOCX/DOC content and generated previews/results on the shared encrypted repository and pass document references, never document bytes, through events.
5. Test browser-session expiry and attended MFA recovery during business hours before an emergency occurs; do not bypass MFA or CAPTCHA.
6. Run one active synthetic transaction through each direction continuously. It must verify source observation, durable publication, target UI commit, and reverse visibility; a `/live` check alone is insufficient.
7. Drain document workers for long-running jobs; do not block listener rollout on a model backlog.
8. For OpenRPA targets, monitor queued job age, attempts, expired leases, and permanent failures. A robot must verify the UI and return a target record ID before reporting success.
9. Restore drills must prove that event claims, snapshots, mappings, robot jobs, document jobs/reviews/policies, training samples/evaluations, action rules/runs/leases, repository originals/previews/results, and NATS retained events remain consistent.
10. Replace placeholder images, keys, selectors, and URLs, then execute real Salesforce, custom-app, OpenRPA, and model-inference acceptance tests in staging.
11. Alert on open circuits and use bounded-rate dead-letter replay during recovery. Query PostgreSQL ledger counts for exact accounting; never use Prometheus as the system of record.
12. Include workflows, platform circuits, and the event ledger in backup/restore and retention drills. Do not purge ledger history needed for compliance or revenue reconciliation.
