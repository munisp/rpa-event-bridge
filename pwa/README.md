# Bridge Control PWA

Installable setup, governance, and operations console for Legacy Event Bridge 3.1.

## Run against an API

The Python wheel serves the compiled console at `/console/`. Static assets require no credentials. API requests support the existing `X-API-Key` flow, an OIDC bearer token, or an OIDC Authorization Code + PKCE browser session. APISIX can enforce the same authentication boundary in front of FastAPI.

For development:

```bash
npm ci
npm run dev
```

Open the Vite URL, enter the bridge API origin, then use SSO or an API key. Demonstration mode is clearly labeled and never presents simulated actions as live changes. API keys and bearer tokens remain in memory; cookie sessions use the server-issued signed session and CSRF token rather than browser storage.

OIDC users see their assigned `viewer`, `operator`, `developer`, `approver`, or `admin` roles. The server remains the authorization authority: hiding an action in the console is not a security control. Cookie-authenticated mutations include CSRF protection, and the live-event stream uses authenticated `fetch`/SSE without credentials in its URL.

## Build and package

```bash
npm ci
npm run build
rm -rf ../src/legacy_bridge/console
cp -R dist ../src/legacy_bridge/console
```

The build includes a manifest, maskable icons, standalone launch, and an auto-updating service worker. Static assets are cached; HTML navigations and API responses are network-only. Copy the complete `dist` directory so hashed assets, icons, and service-worker files remain consistent.

## Functional areas

- Exact ledger and route overview, connector health, concurrency, circuits, and recovery probes.
- Guided platform/route configuration with server validation and YAML export.
- Governed recording, restricted Playwright Codegen import, replay evidence, approval, canary, activation, rollback, and optional Temporal rollout.
- Event-history lookup and bounded single/bulk dead-letter replay.
- Interactive connection preflight and visual route/field-mapping previews.
- Workflow debugging, immutable draft revisions, and human-approved selector suggestions.
- Owned human recovery tasks and actionable notification rules/deliveries.
- Ordered live operations with authenticated SSE resume and reconnect.
- Connector SDK manifests, workflow/route templates, and capture-mode setup for outbox, Debezium CDC, database polling, file drops, and adaptive UI polling.
- Reconciliation and source-wins, target-wins, merge, or ignore conflict resolution.
- Managed browser sessions, execution-time secret references, quarantine, recovery, and revocation.
- Reviewed configuration promotion with approval separation, immutable artifacts, and optional Git commits.
- Complete document-intelligence intake for PDF, DOCX, and DOC files or existing repository references, with durable job status, attempts, exact policy versions, errors, and held-review navigation.
- Evidence-based document review with secure authenticated original/preview access, affected-field-only corrections, validation findings, source labels, pages, methods, excerpts, confidence, and bounding boxes. Review-required results are not published before approval.
- Canonical document-schema and client-mapping-profile governance with JSON draft editors, immutable versions, separate activation, creator/approver separation, and correction-created alias drafts that never activate automatically.
- Document Training Studio with visual canonical fields, representative PDF/DOCX/DOC upload, secure original preview, expected values, accepted/rejected aliases, explicit absent fields, immutable profile revisions, disjoint held-out evaluation, five summary metrics, per-field scores, and regression baselines.
- Event Action Engine with visual sequential/parallel chains for email, webhook, OAuth2 API, Slack, Teams, route, robot, inline document-analysis, and decision-service steps; typed response/output allowlists, numeric bounds, decision outcome policies, dry-run matching, payload allowlists, retry/approval controls, run filters, sensitive approval, cancellation/replay, allowlisted context, and attempt/response evidence. Includes a healthcare PDF → external days calculation → RPA demonstration.
- Desktop, virtual-application, mainframe, packaged-application, OpenRPA, UiPath, and Automation Anywhere adapter operations.

Setup export and draft revisions do not mutate or activate running configuration. Review generated selectors, provide environment-based secrets, apply migrations, obtain the required approvals, and promote through the normal deployment process. MFA/CAPTCHA recovery is attended; the console never attempts to bypass either control.
