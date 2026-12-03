# Bridge Control PWA

Installable setup and operations console for Legacy Event Bridge.

## Run against an API

The Python wheel already serves the compiled console at `/console/`. Static assets require no key; all API calls use `X-API-Key` and the existing FastAPI/APISIX authentication.

For development:

```bash
npm ci
npm run dev
```

Open the Vite URL, enter the bridge API origin and an operator key, or use the clearly labeled demonstration mode. API keys are retained only in memory and are not written to local storage.

## Build and package

```bash
npm ci
npm run build
rm -rf ../src/legacy_bridge/console
cp -R dist ../src/legacy_bridge/console
```

The build includes a manifest, maskable icons, standalone launch, and auto-updating service worker. Static assets are cached; HTML navigations and API responses are network-only.

## Functional areas

- Exact ledger and route overview.
- Guided platform/route configuration with server validation and YAML export.
- Connector, concurrency, circuit, and recovery-probe inspection.
- Governed recording and restricted Playwright Codegen import.
- Replay evidence, approval, canary, activation, rollback, and optional Temporal rollout.
- Event-history lookup and bounded single/bulk dead-letter replay.

Setup export does not mutate running configuration. Review generated selectors, provide environment-based secrets, migrate, and restart through the normal deployment process.
