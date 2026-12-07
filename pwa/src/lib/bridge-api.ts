export interface Platform {
  name: string; enabled: boolean; worker_pool: string; max_concurrency: number
  base_url?: string; source_connector?: string; target_connector?: string; route_count: number
  circuit_breaker: { enabled: boolean; failure_threshold: number; recovery_seconds: number }
  circuit?: { state: string; failure_count: number; generation: number; half_open_inflight: boolean; last_error: string }
}
export interface Route {
  name: string; event_type: string; source: string; target: string; operation: string
  fields: string[]; mappings?: FieldMapping[]
}
export interface FieldMapping {
  source: string; target: string; transform: string; constant?: unknown
  lookup?: Record<string, unknown>; fallback?: unknown; required?: boolean
}
export interface Workflow {
  workflow_id: string; platform: string; name: string; version: number; status: string
  created_by: string; approved_by: string; steps: Record<string, unknown>[]
  verify: Record<string, unknown>[]; successful_replays: number; required_successful_replays: number
  replay_failures: number; updated_at: string; last_replay_error?: string
}
export interface DeadLetter {
  route: string; event_id: string; error: string; payload: Record<string, unknown>; created_at: string
}
export interface BridgeData {
  platforms: Platform[]; routes: Route[]; workflows: Workflow[]; deadLetters: DeadLetter[]
  capabilities: { version: string; workflow_replay: boolean; console: boolean; temporal: { enabled: boolean }; oidc?: boolean; notifications?: boolean; promotion?: boolean; capture_modes?: string[]; robot_modes?: string[] }
  counts: { event_count: number; transition_count: number }
}
export interface AuthUser { subject: string; name?: string; roles: string[]; auth_type: string; csrf_token?: string }
export type ControlRecord = Record<string, any>
export interface LiveEvent {
  sequence: number; event_type: string; platform: string; route: string
  reference_id: string; detail: string; occurred_at: string
}
export interface ControlData {
  overview: ControlRecord; preflights: ControlRecord[]; routes: Route[]; tasks: ControlRecord[]
  rules: ControlRecord[]; deliveries: ControlRecord[]; events: LiveEvent[]
  connectors: ControlRecord[]; templates: ControlRecord[]; runs: ControlRecord[]
  findings: ControlRecord[]; sessions: ControlRecord[]; changes: ControlRecord[]
  documents: ControlRecord[]; documentJobs: ControlRecord[]; documentSchemas: ControlRecord[]
  documentProfiles: ControlRecord[]; trainingSamples: ControlRecord[]; documentEvaluations: ControlRecord[]
  documentTriggers: ControlRecord[]
  actionRules: ControlRecord[]; actionRuns: ControlRecord[]; selectors: ControlRecord[]
  errors: string[]
}

const text = (value: unknown, fallback = '') => value === undefined || value === null ? fallback : String(value)

export class BridgeClient {
  baseUrl: string
  private apiKey: string
  private bearerToken = ''
  private csrfToken = ''
  user: AuthUser | null = null

  constructor(baseUrl: string, apiKey = '', bearerToken = '') {
    this.baseUrl = baseUrl.replace(/\/$/, '')
    this.apiKey = apiKey
    this.bearerToken = bearerToken
  }

  private headers(json = true): HeadersInit {
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (json) headers['Content-Type'] = 'application/json'
    if (this.apiKey) headers['X-API-Key'] = this.apiKey
    if (this.bearerToken) headers.Authorization = `Bearer ${this.bearerToken}`
    if (this.csrfToken) headers['X-CSRF-Token'] = this.csrfToken
    return headers
  }

  async request<T = Record<string, any>>(path: string, init: RequestInit = {}): Promise<T> {
    const method = (init.method || 'GET').toUpperCase()
    const headers = new Headers(this.headers(init.body !== undefined))
    if (init.headers) new Headers(init.headers).forEach((value, key) => headers.set(key, value))
    if (['GET', 'HEAD', 'OPTIONS'].includes(method)) headers.delete('X-CSRF-Token')
    const response = await fetch(`${this.baseUrl}${path}`, {
      ...init, method, headers, credentials: 'include', cache: 'no-store',
    })
    const type = response.headers.get('content-type') || ''
    const payload = type.includes('json') ? await response.json() : { detail: await response.text() }
    if (!response.ok) {
      const detail = typeof payload.detail === 'string' ? payload.detail : JSON.stringify(payload.detail || payload)
      throw new Error(`${response.status}: ${detail}`)
    }
    return payload as T
  }

  /** Fetch a file (e.g. a recording video) with the same sign-in as API calls; null when there is none. */
  async blob(path: string): Promise<Blob | null> {
    const headers = new Headers(this.headers(false))
    headers.delete('X-CSRF-Token')
    const response = await fetch(`${this.baseUrl}${path}`, { headers, credentials: 'include', cache: 'no-store' })
    if (response.status === 404) return null
    if (!response.ok) throw new Error(`${response.status}: could not load the file`)
    return response.blob()
  }

  /** WebSocket address for a live API path (same host as the API). */
  wsUrl(path: string) {
    const base = this.baseUrl || window.location.origin
    return base.replace(/^http/, 'ws') + path
  }
  /** First WebSocket message: API-key users authenticate here, never in the URL; Keycloak users use their cookie. */
  wsHello(): Record<string, string> { return this.apiKey ? { api_key: this.apiKey } : {} }

  get<T = Record<string, any>>(path: string) { return this.request<T>(path) }
  post<T = Record<string, any>>(path: string, body: unknown = {}) {
    return this.request<T>(path, { method: 'POST', body: JSON.stringify(body) })
  }
  control<T = Record<string, any>>(path: string, init: RequestInit = {}) {
    return this.request<T>(`/api/v1/control${path}`, init)
  }
  controlPost<T = Record<string, any>>(path: string, body: unknown = {}) {
    return this.control<T>(path, { method: 'POST', body: JSON.stringify(body) })
  }

  async me() {
    this.user = await this.get<AuthUser>('/api/v1/auth/me')
    this.csrfToken = this.user.csrf_token || ''
    return this.user
  }
  async oidcLogin() {
    const result = await this.get<{ authorization_url: string }>('/api/v1/auth/oidc/login')
    window.location.assign(result.authorization_url)
  }
  async logout() {
    await this.post('/api/v1/auth/logout')
    this.user = null
    this.csrfToken = ''
  }

  async load(): Promise<BridgeData> {
    const [platforms, routes, workflows, deadLetters, capabilities, counts] = await Promise.all([
      this.get<{ platforms: Platform[] }>('/api/v1/platforms'),
      this.get<{ routes: Route[] }>('/api/v1/routes'),
      this.get<{ items?: Workflow[]; workflows?: Workflow[] }>('/api/v1/workflows'),
      this.get<{ items: DeadLetter[] }>('/api/v1/dead-letters?limit=100'),
      this.get<BridgeData['capabilities']>('/api/v1/capabilities'),
      this.get<BridgeData['counts']>('/api/v1/event-counts'),
    ])
    // GET /api/v1/platforms has no live circuit state; read each platform's circuit so the console shows real breakers.
    const withCircuits = await Promise.all(platforms.platforms.map(async (platform) => {
      try { return { ...platform, circuit: await this.get<NonNullable<Platform['circuit']>>(`/api/v1/platforms/${encodeURIComponent(platform.name)}/circuit`) } }
      catch { return platform }
    }))
    return { platforms: withCircuits, routes: routes.routes, workflows: workflows.items ?? workflows.workflows ?? [], deadLetters: deadLetters.items, capabilities, counts }
  }

  async loadControl(): Promise<ControlData> {
    const queries: [keyof ControlData, string][] = [
      ['overview', '/overview'], ['preflights', '/preflights'], ['routes', '/routes'],
      ['tasks', '/tasks'], ['rules', '/notifications/rules'], ['deliveries', '/notifications/deliveries'],
      ['events', '/events?limit=100&latest=true'], ['connectors', '/connectors'], ['templates', '/templates'],
      ['runs', '/reconciliation/runs'], ['findings', '/reconciliation/findings'], ['sessions', '/sessions'],
      ['changes', '/changes'], ['documents', '/documents'], ['documentJobs', '/documents/jobs'],
      ['documentSchemas', '/documents/schemas'], ['documentProfiles', '/documents/profiles'], ['documentTriggers', '/documents/triggers'],
      ['trainingSamples', '/documents/training/samples'], ['documentEvaluations', '/documents/training/evaluations'],
      ['actionRules', '/actions/rules'], ['actionRuns', '/actions/runs'], ['selectors', '/selectors'],
    ]
    const settled = await Promise.allSettled(queries.map(([, path]) => this.control<ControlRecord>(path)))
    const result: ControlRecord = { errors: [] }
    settled.forEach((item, index) => {
      const [key, path] = queries[index]
      if (item.status === 'fulfilled') {
        const value = item.value
        result[key] = key === 'overview' ? value : (value.items || value.routes || [])
      } else if (key !== 'changes' || !String(item.reason).includes('403')) {
        result.errors.push(`${path}: ${item.reason instanceof Error ? item.reason.message : String(item.reason)}`)
      }
    })
    return result as ControlData
  }

  async documentContent(reviewId: string, preview = false): Promise<{ blob: Blob; filename: string; mediaType: string }> {
    const response = await fetch(`${this.baseUrl}/api/v1/control/documents/${encodeURIComponent(reviewId)}/content?preview=${preview}`, {
      headers: this.headers(false), credentials: 'include', cache: 'no-store',
    })
    if (!response.ok) {
      const type = response.headers.get('content-type') || ''
      const payload = type.includes('json') ? await response.json() : { detail: await response.text() }
      throw new Error(`${response.status}: ${payload.detail || 'Document content unavailable'}`)
    }
    const disposition = response.headers.get('content-disposition') || ''
    const filename = disposition.match(/filename\*?=(?:UTF-8''|\")?([^\";]+)/i)?.[1] || `document-${reviewId}`
    return { blob: await response.blob(), filename: decodeURIComponent(filename), mediaType: response.headers.get('content-type') || 'application/octet-stream' }
  }

  async trainingContent(sampleId: string): Promise<{ blob: Blob; filename: string; mediaType: string }> {
    const response = await fetch(`${this.baseUrl}/api/v1/control/documents/training/samples/${encodeURIComponent(sampleId)}/content`, {
      headers: this.headers(false), credentials: 'include', cache: 'no-store',
    })
    if (!response.ok) {
      const payload = await response.json().catch(() => ({ detail: 'Training content unavailable' }))
      throw new Error(`${response.status}: ${payload.detail || 'Training content unavailable'}`)
    }
    const disposition = response.headers.get('content-disposition') || ''
    const filename = disposition.match(/filename\*?=(?:UTF-8''|\")?([^\";]+)/i)?.[1] || `training-${sampleId}`
    return { blob: await response.blob(), filename: decodeURIComponent(filename), mediaType: response.headers.get('content-type') || 'application/octet-stream' }
  }

  async streamEvents(after: number, onEvent: (event: LiveEvent) => void, signal: AbortSignal) {
    const response = await fetch(`${this.baseUrl}/api/v1/control/events/stream?after=${after}`, {
      headers: this.headers(false), credentials: 'include', cache: 'no-store', signal,
    })
    if (!response.ok) throw new Error(`${response.status}: ${await response.text()}`)
    if (!response.body) throw new Error('Live event streaming is unavailable in this browser')
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    while (!signal.aborted) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const frames = buffer.split(/\r?\n\r?\n/)
      buffer = frames.pop() || ''
      for (const frame of frames) {
        const data = frame.split(/\r?\n/).filter(line => line.startsWith('data:')).map(line => line.slice(5).trim()).join('\n')
        if (data) onEvent(JSON.parse(data) as LiveEvent)
      }
    }
  }
}

export const demoData: BridgeData = {
  platforms: [
    { name: 'custom_app', enabled: true, worker_pool: 'browser-a', max_concurrency: 2, route_count: 2, source_connector: 'playwright', target_connector: 'playwright', circuit_breaker: { enabled: true, failure_threshold: 5, recovery_seconds: 30 }, circuit: { state: 'closed', failure_count: 0, generation: 4, half_open_inflight: false, last_error: '' } },
    { name: 'salesforce', enabled: true, worker_pool: 'browser-b', max_concurrency: 1, route_count: 2, source_connector: 'playwright', target_connector: 'playwright', circuit_breaker: { enabled: true, failure_threshold: 5, recovery_seconds: 30 }, circuit: { state: 'half_open', failure_count: 5, generation: 3, half_open_inflight: true, last_error: 'Controlled probe after a login timeout' } },
  ],
  routes: [{ name: 'customer-to-salesforce', event_type: 'customer.changed', source: 'custom_app', target: 'salesforce', operation: 'upsert', fields: ['name', 'email', 'status'] }, { name: 'status-to-custom-app', event_type: 'account.changed', source: 'salesforce', target: 'custom_app', operation: 'upsert', fields: ['status', 'owner'] }],
  workflows: [{ workflow_id: 'workflow-custom-app-upsert', platform: 'salesforce', name: 'account-upsert', version: 4, status: 'active', created_by: 'integration-dev', approved_by: 'release-owner', steps: [{ action: 'fill', selector: '#name', value: '{{ event.payload.name }}' }], verify: [{ action: 'assert_text', selector: '[data-save-state]', text: 'Saved' }], successful_replays: 3, required_successful_replays: 2, replay_failures: 0, updated_at: new Date().toISOString() }],
  deadLetters: [{ route: 'customer-to-salesforce', event_id: '01d4b28e-demo-4e13-a9a2-event', error: 'Save confirmation was not observed; automatic retries exhausted.', payload: { source_record_id: 'CUS-1042', source_version: '18' }, created_at: new Date().toISOString() }],
  capabilities: { version: '3.3.0-demo', workflow_replay: true, console: true, temporal: { enabled: false }, oidc: true, notifications: true, promotion: true, capture_modes: ['playwright', 'outbox', 'database', 'cdc', 'file'], robot_modes: ['openrpa', 'uipath', 'automation_anywhere', 'desktop', 'mainframe'] },
  counts: { event_count: 2214, transition_count: 8856 },
}

export function demoControl(routes: Route[] = demoData.routes): ControlData {
  return {
    overview: { open_tasks: 2, open_findings: 1, pending_documents: 1, notifications: true, oidc: true, promotion: true },
    preflights: [{ report_id: 'preflight-demo', status: 'warning', created_at: new Date().toISOString(), checks: [
      { component: 'store', status: 'passed', detail: 'PostgreSQL ledger is writable', duration_ms: 8 },
      { component: 'browser', platform: 'salesforce', status: 'warning', detail: 'Attended authentication recovery required', remediation: 'Assign an operator and complete the approved sign-in flow.', duration_ms: 142 },
    ] }],
    routes,
    tasks: [{ task_id: 'task-demo-auth', kind: 'authentication', title: 'Salesforce sign-in needs attended recovery', platform: 'salesforce', route: 'customer-to-salesforce', status: 'open', created_at: new Date().toISOString(), evidence: { circuit: 'half_open' } }],
    rules: [{ rule_id: 'critical-webhook', name: 'Critical operations', enabled: true, channel: 'webhook', destination: 'https://ops.example.test/bridge', severity: 'critical', event_patterns: ['*.dead_letter'], dedup_minutes: 15 }],
    deliveries: [{ delivery_id: 'delivery-demo', rule_id: 'critical-webhook', event_type: 'event.dead_letter', status: 'sent', attempts: 1, created_at: new Date().toISOString() }],
    events: [{ sequence: 42, event_type: 'event.applied', platform: 'salesforce', route: 'customer-to-salesforce', reference_id: 'CUS-1041', detail: 'Verified target write', occurred_at: new Date().toISOString() }],
    connectors: [{ connector_id: 'playwright-official', name: 'Playwright browser connector', version: '3.3.0', api_version: 'v1', kind: 'bidirectional', modes: ['playwright'], capabilities: ['record', 'replay', 'semantic-locators'], isolation: 'process', enabled: true }],
    templates: [{ template_id: 'bidirectional-upsert', name: 'Bidirectional verified upsert', category: 'route', version: '1.0.0', description: 'Two routes with mappings and post-write verification.', approved: true }],
    runs: [{ run_id: 'recon-demo', route: 'customer-to-salesforce', status: 'completed', scanned: 1284, findings: 1, created_at: new Date().toISOString() }],
    findings: [{ finding_id: 'finding-demo', run_id: 'recon-demo', route: 'customer-to-salesforce', source_record_id: 'CUS-1042', kind: 'field_mismatch', status: 'open', source: { status: 'Active' }, target: { status: 'Pending' } }],
    sessions: [{ session_id: 'session-salesforce', platform: 'salesforce', worker_pool: 'browser-b', provider: 'vault', credential_reference: 'legacy/salesforce', state: 'expired', generation: 3, updated_at: new Date().toISOString() }],
    changes: [{ change_id: 'change-demo', title: 'Tighten Salesforce retry policy', environment: 'staging', status: 'validated', created_by: 'integration-dev', configuration: { processing: { max_attempts: 6 } }, sha256: '0c8f…demo', diff: 'max_attempts: 5 → 6', created_at: new Date().toISOString() }],
    documents: [{ review_id: 'document-demo', document_id: 'invoice-1042', event_id: 'document-event-demo', source: 'custom_app', source_record_id: 'CUS-1042', client_id: 'acme', document_type: 'invoice', schema_id: 'invoice-canonical', schema_version: 2, profile_id: 'acme-invoice', profile_version: 1, document_ref: 'a94a8fe5ccb19ba61c4c0873d391e987982fbbd3a8f3f9c857f18e04e5c6d7e8f9', source_format: 'pdf', status: 'pending', confidence: .71, page_count: 2, engines: ['docling', 'paddleocr'], fields: { invoice_number: 'INV-1042', invoice_date: '2026-11-30', subtotal: 1600, tax: 80, total: 1840 }, corrected_fields: {}, review_fields: ['total', 'invoice_date'], field_evidence: {
      invoice_number: { value: 'INV-1042', raw_value: 'INV-1042', confidence: .98, status: 'valid', evidence: { source_label: 'Invoice No.', page: 1, method: 'native_text', excerpt: 'Invoice No. INV-1042', bounding_box: [412, 82, 548, 101] } },
      invoice_date: { value: '2026-11-30', raw_value: '30 Nov 2026', confidence: .64, status: 'valid', evidence: { source_label: 'Date of issue', page: 1, method: 'paddleocr', excerpt: 'Date of issue 30 Nov 2026', bounding_box: [408, 108, 556, 127] } },
      subtotal: { value: 1600, raw_value: '$1,600.00', confidence: .96, status: 'valid', evidence: { source_label: 'Net amount', page: 2, method: 'native_text', excerpt: 'Net amount $1,600.00' } },
      tax: { value: 80, raw_value: '$80.00', confidence: .94, status: 'valid', evidence: { source_label: 'VAT', page: 2, method: 'native_text', excerpt: 'VAT $80.00' } },
      total: { value: 1840, raw_value: '$1,840.00', confidence: .71, status: 'invalid', evidence: { source_label: 'Amount payable', page: 2, method: 'vlm', excerpt: 'Amount payable $1,840.00', bounding_box: [390, 622, 557, 648] } },
    }, validation_issues: [{ field: 'total', code: 'SUM_MISMATCH', message: 'Expected 1680 from subtotal, tax but extracted 1840', severity: 'error' }, { field: 'invoice_date', code: 'LOW_CONFIDENCE', message: 'Field confidence is below the client review threshold', severity: 'warning' }], unmapped_labels: ['Customer reference'], alias_suggestions: {}, provenance: { total: { page: 2, source_label: 'Amount payable' } }, created_at: new Date().toISOString(), updated_at: new Date().toISOString() }],
    documentJobs: [{ job_id: 'job-demo-review', event_id: 'document-event-demo', document_id: 'invoice-1042', document_ref: 'a94a8fe5…', client_id: 'acme', document_type: 'invoice', schema_id: 'invoice-canonical', profile_id: 'acme-invoice', source: 'custom_app', source_record_id: 'CUS-1042', status: 'review_required', attempts: 1, review_id: 'document-demo', created_at: new Date(Date.now() - 180000).toISOString(), updated_at: new Date().toISOString() }, { job_id: 'job-demo-complete', event_id: 'document-event-complete', document_id: 'invoice-1039', client_id: 'northwind', document_type: 'invoice', schema_id: 'invoice-canonical', profile_id: 'acme-invoice', source: 'salesforce', source_record_id: 'CUS-1039', status: 'completed', attempts: 1, result_event_id: 'result-event-demo', created_at: new Date(Date.now() - 7200000).toISOString(), updated_at: new Date(Date.now() - 7100000).toISOString(), completed_at: new Date(Date.now() - 7100000).toISOString() }],
    documentTriggers: [{ source: 'custom_app', event_type: 'document.uploaded', result_event_type: 'document.analyzed' }],
    documentSchemas: [{ schema_id: 'invoice-canonical', name: 'Canonical invoice', document_type: 'invoice', version: 2, status: 'active', created_by: 'integration-dev', approved_by: 'release-owner', created_at: new Date(Date.now() - 86400000).toISOString(), fields: [{ name: 'invoice_number', aliases: ['invoice no', 'bill number'], data_type: 'string', required: true }, { name: 'invoice_date', aliases: ['date of issue'], data_type: 'date', required: true }, { name: 'subtotal', aliases: ['net amount'], data_type: 'number', required: true, minimum: 0 }, { name: 'tax', aliases: ['vat', 'tax amount'], data_type: 'number', required: true, minimum: 0 }, { name: 'total', aliases: ['amount payable', 'grand total'], data_type: 'number', required: true, minimum: 0 }], cross_field_rules: [{ kind: 'sum_equals', fields: ['subtotal', 'tax'], target: 'total', tolerance: .01 }] }, { schema_id: 'invoice-canonical', name: 'Canonical invoice', document_type: 'invoice', version: 3, status: 'draft', created_by: 'integration-dev', approved_by: '', created_at: new Date().toISOString(), fields: [{ name: 'purchase_order', aliases: ['po number'], data_type: 'string', required: false }], cross_field_rules: [] }],
    documentProfiles: [{ profile_id: 'acme-invoice', client_id: 'acme', document_type: 'invoice', version: 1, status: 'active', created_by: 'integration-dev', approved_by: 'release-owner', created_at: new Date(Date.now() - 86400000).toISOString(), aliases: { invoice_number: ['Inv #'], total: ['Balance due'] }, required_fields: ['invoice_number', 'total'], date_formats: ['%d %b %Y'], examples: [{ excerpt: 'Inv # INV-1001 Balance due $420.00', fields: { invoice_number: 'INV-1001', total: 420 } }] }, { profile_id: 'acme-invoice', client_id: 'acme', document_type: 'invoice', version: 2, status: 'draft', based_on: 'document-demo', created_by: 'reviewer-demo', approved_by: '', created_at: new Date().toISOString(), aliases: { total: ['Amount payable'] }, required_fields: ['invoice_number', 'total'], date_formats: ['%d %b %Y'], examples: [] }],
    trainingSamples: [
      { sample_id: 'sample-training-demo', client_id: 'acme', document_type: 'invoice', schema_id: 'invoice-canonical', schema_version: 2, profile_id: 'acme-invoice', profile_version: 1, document_id: 'training-invoice-1042', document_ref: 'a94a8fe5ccb19ba61c4c0873d391e987982fbbd3a8f3f9c857f18e04e5c6d7e8f9', filename: 'acme-invoice-1042.pdf', media_type: 'application/pdf', split: 'training', status: 'ready', extracted_fields: { invoice_number: 'INV-1042', invoice_date: '2026-11-30', subtotal: 1600, tax: 80, total: 1840 }, expected_fields: { invoice_number: 'INV-1042', invoice_date: '2026-11-30', subtotal: 1600, tax: 80, total: 1680 }, accepted_aliases: { total: ['Amount payable'] }, rejected_aliases: { invoice_number: ['Customer reference'] }, absent_fields: [], field_evidence: { invoice_number: { value: 'INV-1042', raw_value: 'INV-1042', confidence: .98, status: 'valid', evidence: { source_label: 'Invoice No.', page: 1, method: 'native_text', excerpt: 'Invoice No. INV-1042' } }, total: { value: 1840, raw_value: '$1,840.00', confidence: .71, status: 'invalid', evidence: { source_label: 'Amount payable', page: 2, method: 'vlm', excerpt: 'Amount payable $1,840.00' } } }, alias_suggestions: { total: ['Amount payable', 'Balance due'] }, page_count: 2, engines: ['docling', 'paddleocr'], created_at: new Date(Date.now() - 3600000).toISOString(), updated_at: new Date().toISOString() },
      { sample_id: 'sample-evaluation-demo', client_id: 'acme', document_type: 'invoice', schema_id: 'invoice-canonical', schema_version: 2, profile_id: 'acme-invoice', profile_version: 2, document_id: 'evaluation-invoice-1050', document_ref: 'b94a8fe5ccb19ba61c4c0873d391e987982fbbd3a8f3f9c857f18e04e5c6d7e8f9', filename: 'acme-invoice-1050.pdf', media_type: 'application/pdf', split: 'evaluation', status: 'ready', extracted_fields: { invoice_number: 'INV-1050', total: 920 }, expected_fields: { invoice_number: 'INV-1050', total: 920 }, accepted_aliases: {}, rejected_aliases: {}, absent_fields: [], field_evidence: {}, page_count: 1, engines: ['pypdf'], created_at: new Date().toISOString(), updated_at: new Date().toISOString() },
    ],
    documentEvaluations: [{ evaluation_id: 'evaluation-demo', name: 'ACME held-out invoices · December', schema_id: 'invoice-canonical', schema_version: 2, profile_id: 'acme-invoice', profile_version: 2, sample_ids: ['sample-evaluation-demo'], status: 'completed', sample_count: 24, exact_match_rate: .875, field_accuracy: .94, required_completion_rate: .958, validation_pass_rate: .875, human_review_rate: .167, fields: { invoice_number: { expected: 24, matched: 24, missing: 0, incorrect: 0, accuracy: 1 }, invoice_date: { expected: 24, matched: 22, missing: 1, incorrect: 1, accuracy: .917 }, total: { expected: 24, matched: 21, missing: 1, incorrect: 2, accuracy: .875 } }, regressions: ['total: 91.7% → 87.5%'], created_by: 'integration-dev', created_at: new Date().toISOString() }],
    actionRules: [
      { rule_id: 'approved-invoice-automation', name: 'Approved invoice automation', version: 3, status: 'active', event_patterns: ['document.analyzed'], conditions: [{ path: 'payload.client_id', operator: 'eq', value: 'acme' }], payload_allowlist: ['client_id', 'document_id', 'fields.invoice_number', 'fields.total'], execution_mode: 'sequential', stop_on_failure: true, steps: [{ step_id: 'erp', name: 'Create ERP payable', kind: 'oauth2_api', destination: 'https://erp.example.test/payables', token_url: 'https://auth.example.test/oauth/token', client_id_env: 'ERP_CLIENT_ID', client_secret_env: 'ERP_CLIENT_SECRET', payload: { invoice: '{{ payload.fields.invoice_number }}', amount: '{{ payload.fields.total }}' }, max_attempts: 5, approval_required: true }, { step_id: 'email', name: 'Email finance', kind: 'email', destination: 'finance@example.test', subject: 'Invoice {{ payload.fields.invoice_number }} registered', max_attempts: 3 }], created_by: 'integration-dev', approved_by: 'release-owner', created_at: new Date().toISOString() },
      { rule_id: 'healthcare-stay-authorization', name: 'Healthcare stay authorization', version: 1, status: 'active', event_patterns: ['record.changed'], conditions: [{ path: 'payload.client_id', operator: 'eq', value: 'acme' }, { path: 'payload.document_type', operator: 'eq', value: 'clinical_stay' }], payload_allowlist: ['client_id', 'document_type', 'document_id', 'document_ref', 'schema_id', 'profile_id'], execution_mode: 'sequential', stop_on_failure: true, steps: [{ step_id: 'extract', name: 'Extract inpatient stay', kind: 'document_analysis', outputs: [{ source: 'fields.patient_reference', target: 'payload.patient_reference', data_type: 'string', required: true }, { source: 'fields.admission_date', target: 'payload.clinical.admission_date', data_type: 'date', required: true }, { source: 'fields.discharge_date', target: 'payload.clinical.discharge_date', data_type: 'date', required: true }], max_attempts: 3 }, { step_id: 'calculate', name: 'Calculate authorized days', kind: 'decision_service', destination: 'https://rules.example.test/healthcare/days', payload: { patient_reference: '{{ payload.patient_reference }}', admission_date: '{{ payload.clinical.admission_date }}', discharge_date: '{{ payload.clinical.discharge_date }}' }, decision_path: 'decision', allowed_decisions: ['allow'], review_decisions: ['requires_review'], outputs: [{ source: 'days', target: 'payload.authorized_days', data_type: 'integer', required: true, minimum: 0, maximum: 365 }, { source: 'rule_set_version', target: 'payload.decision.rule_set_version', data_type: 'string', required: true }], max_attempts: 5 }, { step_id: 'rpa', name: 'Continue legacy authorization RPA', kind: 'route', target: 'salesforce', operation: 'upsert', max_attempts: 3 }], created_by: 'integration-dev', approved_by: 'release-owner', created_at: new Date().toISOString() },
      { rule_id: 'approved-invoice-automation', name: 'Approved invoice automation', version: 4, status: 'draft', event_patterns: ['document.analyzed'], conditions: [], payload_allowlist: ['client_id'], execution_mode: 'parallel', stop_on_failure: false, steps: [{ step_id: 'slack', name: 'Notify finance channel', kind: 'slack', destination: '', secret_env: 'FINANCE_SLACK_WEBHOOK', body: 'Approved invoice {{ payload.document_id }}', max_attempts: 3 }], created_by: 'integration-dev', approved_by: '', created_at: new Date().toISOString() },
    ],
    actionRuns: [
      { run_id: 'action-run-awaiting', rule_id: 'approved-invoice-automation', rule_version: 3, event_id: 'document-event-demo', event_type: 'document.analyzed', client_id: 'acme', idempotency_key: '9b1cf2…demo', status: 'awaiting_approval', event_context: { event_type: 'document.analyzed', payload: { client_id: 'acme', document_id: 'invoice-1042', fields: { invoice_number: 'INV-1042', total: 1680 } } }, steps: [{ step_id: 'erp', name: 'Create ERP payable', kind: 'oauth2_api', status: 'awaiting_approval', attempts: 0, evidence: [] }, { step_id: 'email', name: 'Email finance', kind: 'email', status: 'pending', attempts: 0, evidence: [] }], created_at: new Date(Date.now() - 240000).toISOString(), updated_at: new Date().toISOString() },
      { run_id: 'action-run-completed', rule_id: 'approved-invoice-automation', rule_version: 3, event_id: 'document-event-complete', event_type: 'document.analyzed', client_id: 'acme', idempotency_key: '7a2cf1…demo', status: 'completed', event_context: { payload: { client_id: 'acme', document_id: 'invoice-1039' } }, steps: [{ step_id: 'erp', name: 'Create ERP payable', kind: 'oauth2_api', status: 'succeeded', attempts: 2, approved_by: 'release-owner', evidence: [{ attempt: 1, started_at: new Date(Date.now() - 90000).toISOString(), finished_at: new Date(Date.now() - 89000).toISOString(), outcome: 'retry', idempotency_key: '7a2cf1…:erp', response_status: 503, detail: 'Service temporarily unavailable' }, { attempt: 2, started_at: new Date(Date.now() - 80000).toISOString(), finished_at: new Date(Date.now() - 79000).toISOString(), outcome: 'succeeded', idempotency_key: '7a2cf1…:erp', response_status: 201, response_excerpt: '{"payable_id":"PAY-1039"}' }] }, { step_id: 'email', name: 'Email finance', kind: 'email', status: 'succeeded', attempts: 1, evidence: [{ attempt: 1, started_at: new Date(Date.now() - 78000).toISOString(), finished_at: new Date(Date.now() - 77000).toISOString(), outcome: 'succeeded', idempotency_key: '7a2cf1…:email' }] }], created_at: new Date(Date.now() - 100000).toISOString(), updated_at: new Date(Date.now() - 77000).toISOString(), completed_at: new Date(Date.now() - 77000).toISOString() },
      { run_id: 'action-run-healthcare', rule_id: 'healthcare-stay-authorization', rule_version: 1, event_id: 'healthcare-event-demo', event_type: 'record.changed', client_id: 'acme', idempotency_key: '4d91af…demo', status: 'completed', event_context: { source_record_id: 'HC-1001', correlation_id: 'episode-1001', payload: { client_id: 'acme', document_id: 'stay-1001', patient_reference: 'HC-1001', clinical: { admission_date: '2026-11-01', discharge_date: '2026-11-05' }, authorized_days: 4, decision: { rule_set_version: 'hc-2026.11' } } }, steps: [{ step_id: 'extract', name: 'Extract inpatient stay', kind: 'document_analysis', status: 'succeeded', attempts: 1, detail: 'Document stay-1001 analyzed with pypdf; 3 governed output(s) mapped', evidence: [{ attempt: 1, started_at: new Date(Date.now() - 70000).toISOString(), finished_at: new Date(Date.now() - 68000).toISOString(), outcome: 'succeeded', idempotency_key: '4d91af…:extract' }] }, { step_id: 'calculate', name: 'Calculate authorized days', kind: 'decision_service', status: 'succeeded', attempts: 1, detail: "Decision 'allow' accepted; 2 governed output(s) mapped", evidence: [{ attempt: 1, started_at: new Date(Date.now() - 68000).toISOString(), finished_at: new Date(Date.now() - 67500).toISOString(), outcome: 'succeeded', idempotency_key: '4d91af…:calculate', response_status: 200, response_excerpt: '{"decision":"allow","days":4,"rule_set_version":"hc-2026.11"}' }] }, { step_id: 'rpa', name: 'Continue legacy authorization RPA', kind: 'route', status: 'succeeded', attempts: 1, detail: 'Completed', evidence: [{ attempt: 1, started_at: new Date(Date.now() - 67500).toISOString(), finished_at: new Date(Date.now() - 66000).toISOString(), outcome: 'succeeded', idempotency_key: '4d91af…:rpa' }] }], created_at: new Date(Date.now() - 70000).toISOString(), updated_at: new Date(Date.now() - 66000).toISOString(), completed_at: new Date(Date.now() - 66000).toISOString() },
      { run_id: 'action-run-dead', rule_id: 'approved-invoice-automation', rule_version: 3, event_id: 'document-event-dead', event_type: 'document.analyzed', client_id: 'acme', idempotency_key: '1c4bf8…demo', status: 'dead_letter', event_context: { payload: { client_id: 'acme', document_id: 'invoice-1034' } }, steps: [{ step_id: 'erp', name: 'Create ERP payable', kind: 'oauth2_api', status: 'dead_letter', attempts: 5, detail: 'HTTP 422: supplier reference is required', evidence: [{ attempt: 5, started_at: new Date(Date.now() - 500000).toISOString(), finished_at: new Date(Date.now() - 499000).toISOString(), outcome: 'failed', idempotency_key: '1c4bf8…:erp', response_status: 422, detail: 'Supplier reference is required' }] }, { step_id: 'email', name: 'Email finance', kind: 'email', status: 'skipped', attempts: 0, evidence: [] }], created_at: new Date(Date.now() - 600000).toISOString(), updated_at: new Date(Date.now() - 499000).toISOString(), completed_at: new Date(Date.now() - 499000).toISOString() },
    ],
    selectors: [{ suggestion_id: 'selector-demo', workflow_id: 'workflow-custom-app-upsert', step_index: 0, strategy: 'visual_anchor', confidence: .89, status: 'proposed', current: { selector: '#name' }, proposed: { role: 'textbox', name: 'Account name' }, created_at: new Date().toISOString() }],
    errors: [],
  }
}

export function fieldOptions(payload: Record<string, unknown>) {
  return Object.keys(payload).map(key => ({ key, value: text(payload[key]) }))
}
