export type Platform = {
  name: string
  enabled: boolean
  worker_pool: string
  max_concurrency: number
  source_connector: string | null
  target_connector: string | null
  route_count: number
  circuit_breaker: { enabled: boolean; failure_threshold: number }
  circuit?: Circuit
}

export type Circuit = {
  platform: string
  state: 'closed' | 'open' | 'half_open'
  failure_count: number
  generation: number
  half_open_inflight: boolean
  last_error: string
  updated_at: string
}

export type Route = {
  name: string
  event_type: string
  source: string
  target: string
  operation: string
  fields: string[]
}

export type Workflow = {
  workflow_id: string
  platform: string
  name: string
  version: number
  status: 'draft' | 'validated' | 'approved' | 'canary' | 'active' | 'retired'
  successful_replays: number
  required_successful_replays: number
  replay_failures: number
  last_replay_error: string
  created_by: string
  approved_by: string | null
  updated_at: string
  steps: Array<Record<string, unknown>>
  verify: Array<Record<string, unknown>>
}

export type DeadLetter = {
  route: string
  event_id: string
  error?: string
  created_at?: string
}

export type Capabilities = {
  version: string
  console: boolean
  workflow_replay: boolean
  documents: boolean
  temporal: { enabled: boolean; address: string; namespace: string; task_queue: string }
}

export type BridgeData = {
  platforms: Platform[]
  routes: Route[]
  workflows: Workflow[]
  deadLetters: DeadLetter[]
  capabilities: Capabilities
  counts: { event_count: number; transition_count: number }
}

export class APIError extends Error {
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

export class BridgeClient {
  private baseUrl: string
  private apiKey: string
  constructor(baseUrl: string, apiKey: string) {
    this.baseUrl = baseUrl
    this.apiKey = apiKey
  }

  async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const response = await fetch(`${this.baseUrl.replace(/\/$/, '')}${path}`, {
      ...init,
      headers: {
        'Content-Type': 'application/json',
        'X-API-Key': this.apiKey,
        ...init.headers,
      },
    })
    if (!response.ok) {
      const body = await response.json().catch(() => ({ detail: response.statusText }))
      const detail = Array.isArray(body.detail)
        ? body.detail.map((item: { msg?: string }) => item.msg || 'Invalid field').join('; ')
        : body.detail || `Request failed (${response.status})`
      throw new APIError(String(detail), response.status)
    }
    return response.json() as Promise<T>
  }

  async load(): Promise<BridgeData> {
    const [platforms, routes, workflows, deadLetters, capabilities, counts] = await Promise.all([
      this.request<{ platforms: Platform[] }>('/api/v1/platforms'),
      this.request<{ routes: Route[] }>('/api/v1/routes'),
      this.request<{ workflows: Workflow[] }>('/api/v1/workflows'),
      this.request<{ items: DeadLetter[] }>('/api/v1/dead-letters?limit=100'),
      this.request<Capabilities>('/api/v1/capabilities'),
      this.request<{ event_count: number; transition_count: number }>('/api/v1/event-counts'),
    ])
    const withCircuits = await Promise.all(platforms.platforms.map(async (platform) => ({
      ...platform,
      circuit: await this.request<Circuit>(`/api/v1/platforms/${platform.name}/circuit`),
    })))
    return {
      platforms: withCircuits,
      routes: routes.routes,
      workflows: workflows.workflows,
      deadLetters: deadLetters.items,
      capabilities,
      counts,
    }
  }
}

export const demoData: BridgeData = {
  platforms: [
    { name: 'salesforce', enabled: true, worker_pool: 'revenue', max_concurrency: 2, source_connector: 'playwright', target_connector: 'playwright', route_count: 2, circuit_breaker: { enabled: true, failure_threshold: 5 }, circuit: { platform: 'salesforce', state: 'closed', failure_count: 0, generation: 8, half_open_inflight: false, last_error: '', updated_at: new Date().toISOString() } },
    { name: 'custom_app', enabled: true, worker_pool: 'revenue', max_concurrency: 2, source_connector: 'outbox', target_connector: 'playwright', route_count: 2, circuit_breaker: { enabled: true, failure_threshold: 5 }, circuit: { platform: 'custom_app', state: 'closed', failure_count: 0, generation: 3, half_open_inflight: false, last_error: '', updated_at: new Date().toISOString() } },
    { name: 'finance_system', enabled: true, worker_pool: 'backoffice', max_concurrency: 1, source_connector: 'playwright', target_connector: 'openrpa', route_count: 1, circuit_breaker: { enabled: true, failure_threshold: 3 }, circuit: { platform: 'finance_system', state: 'half_open', failure_count: 3, generation: 5, half_open_inflight: true, last_error: 'Authentication probe timed out', updated_at: new Date().toISOString() } },
  ],
  routes: [
    { name: 'custom_to_salesforce', event_type: 'record.changed', source: 'custom_app', target: 'salesforce', operation: 'upsert', fields: ['name', 'status', 'email'] },
    { name: 'salesforce_to_custom', event_type: 'record.changed', source: 'salesforce', target: 'custom_app', operation: 'upsert', fields: ['name', 'status', 'email'] },
    { name: 'invoice_to_finance', event_type: 'invoice.approved', source: 'custom_app', target: 'finance_system', operation: 'create_invoice', fields: ['number', 'total', 'customer'] },
  ],
  workflows: [
    { workflow_id: '2e647f4e-5247-5b1e-a07c-7561828c8521', platform: 'salesforce', name: 'upsert', version: 4, status: 'active', successful_replays: 3, required_successful_replays: 2, replay_failures: 0, last_replay_error: '', created_by: 'integration-admin', approved_by: 'change-manager', updated_at: new Date().toISOString(), steps: [{}, {}, {}, {}, {}], verify: [{}] },
    { workflow_id: '762a6cf1-cb9e-5e53-87e4-e3adcb2647f0', platform: 'finance_system', name: 'create_invoice', version: 2, status: 'validated', successful_replays: 2, required_successful_replays: 2, replay_failures: 1, last_replay_error: '', created_by: 'finance-admin', approved_by: null, updated_at: new Date(Date.now() - 3600000).toISOString(), steps: [{}, {}, {}], verify: [{}] },
  ],
  deadLetters: [{ route: 'invoice_to_finance', event_id: 'evt_01JYX82M7Q', error: 'Authentication probe timed out', created_at: new Date(Date.now() - 7200000).toISOString() }],
  capabilities: { version: '2.3.0', console: true, workflow_replay: false, documents: true, temporal: { enabled: true, address: 'temporal:7233', namespace: 'production', task_queue: 'legacy-bridge-governance' } },
  counts: { event_count: 12842, transition_count: 51368 },
}
