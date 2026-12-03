import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Activity, ArrowRight, Bell, Bot, Check, CheckCircle2, ChevronRight, CircleAlert,
  ClipboardCheck, CloudCog, Copy, FileCheck2, GitBranch, Inbox, Play,
  Plus, Radio, RefreshCw, Route, Save, Send, ShieldCheck, Sparkles, Square,
  Trash2, UserCheck, WandSparkles, X,
} from 'lucide-react'
import type { AuthUser, BridgeClient, BridgeData, ControlData, ControlRecord, FieldMapping, LiveEvent } from '@/lib/bridge-api'

export type ControlView = 'preflight' | 'designer' | 'studio' | 'inbox' | 'live' | 'notifications' | 'catalog' | 'capture' | 'reconciliation' | 'sessions' | 'promotion' | 'documents' | 'adapters'

type Notify = (message: string, tone?: 'success' | 'error') => void
interface Props {
  view: ControlView; data: ControlData; bridge: BridgeData; client: BridgeClient | null
  demo: boolean; actor: string; user: AuthUser | null; notify: Notify; refresh: () => Promise<void>
}

const pretty = (value: unknown) => JSON.stringify(value ?? {}, null, 2)
const parse = (value: string): Record<string, any> => {
  const result = JSON.parse(value)
  if (!result || Array.isArray(result) || typeof result !== 'object') throw new Error('Expected a JSON object')
  return result
}
const time = (value?: string) => value ? new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }).format(new Date(value)) : '—'

function Page({ eyebrow, title, description, children, actions }: { eyebrow: string; title: string; description: string; children: React.ReactNode; actions?: React.ReactNode }) {
  return <><div className="page-heading"><div><p className="overline">{eyebrow}</p><h1>{title}</h1><p>{description}</p></div>{actions}</div>{children}</>
}
function Pill({ children, tone = '' }: { children: React.ReactNode; tone?: string }) { return <span className={`control-pill ${tone}`}>{children}</span> }
function Empty({ title, detail }: { title: string; detail: string }) { return <div className="control-empty"><Inbox size={22} /><strong>{title}</strong><p>{detail}</p></div> }
function JsonInput({ label, value, onChange, rows = 7 }: { label: string; value: string; onChange: (value: string) => void; rows?: number }) {
  return <label className="json-input">{label}<textarea className="mono" rows={rows} value={value} onChange={event => onChange(event.target.value)} spellCheck={false} /></label>
}
function ControlNotice({ demo }: { demo: boolean }) {
  return demo ? <div className="control-notice"><CircleAlert size={16} /><span>Demonstration mode: forms validate locally, but no production record is changed.</span></div> : null
}
async function copy(value: string, notify: Notify) {
  await navigator.clipboard.writeText(value)
  notify('Copied to clipboard')
}

export default function ControlWorkspace(props: Props) {
  const shared = { ...props, run: async (path: string, body: unknown, success: string) => {
    if (props.demo) { props.notify(`Demo preview: ${success.toLowerCase()}`); return null }
    if (!props.client) { props.notify('Connect a live API first', 'error'); return null }
    try {
      const result = await props.client.controlPost(path, body)
      props.notify(success)
      await props.refresh()
      return result
    } catch (error) {
      props.notify(error instanceof Error ? error.message : String(error), 'error')
      return null
    }
  }}
  switch (props.view) {
    case 'preflight': return <Preflight {...shared} />
    case 'designer': return <Designer {...shared} />
    case 'studio': return <Studio {...shared} />
    case 'inbox': return <RecoveryInbox {...shared} />
    case 'live': return <LiveOperations {...shared} />
    case 'notifications': return <Notifications {...shared} />
    case 'catalog': return <Catalog {...shared} />
    case 'capture': return <Capture {...shared} />
    case 'reconciliation': return <Reconciliation {...shared} />
    case 'sessions': return <Sessions {...shared} />
    case 'promotion': return <Promotion {...shared} />
    case 'documents': return <Documents {...shared} />
    case 'adapters': return <Adapters {...shared} />
  }
}
type WorkspaceProps = Props & { run: (path: string, body: unknown, success: string) => Promise<Record<string, any> | null> }

function Preflight({ data, demo, run, notify }: WorkspaceProps) {
  const [online, setOnline] = useState(false)
  const [busy, setBusy] = useState(false)
  async function execute() {
    setBusy(true)
    try { await run('/preflights', { platforms: [], online }, 'Connection preflight completed') }
    catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
    finally { setBusy(false) }
  }
  const latest = data.preflights[0]
  return <Page eyebrow="ASSURANCE / CONNECTIONS" title="Connection preflight" description="Validate every active connector, secret reference, durable store, bus, and optional online endpoint before rollout." actions={<button className="primary-button" onClick={() => void execute()} disabled={busy}><Play size={16} />{busy ? 'Running checks…' : 'Run preflight'}</button>}>
    <ControlNotice demo={demo} /><div className="control-toolbar"><label className="check-label"><input type="checkbox" checked={online} onChange={event => setOnline(event.target.checked)} />Include allowlisted online connectivity checks</label><span>{data.preflights.length} retained reports</span></div>
    {!latest ? <Empty title="No preflight reports" detail="Run the first check to establish a deployment baseline." /> : <div className="control-stack">{data.preflights.map(report => <section className="control-panel" key={report.report_id}><div className="section-heading"><div><h2>{report.report_id}</h2><p>{time(report.created_at)} · {report.actor || 'system'}</p></div><Pill tone={report.status}>{report.status}</Pill></div><div className="check-list">{report.checks?.map((check: ControlRecord, index: number) => <div className="check-row" key={`${check.component}-${index}`}><span className={`check-icon ${check.status}`}>{check.status === 'passed' ? <Check size={15} /> : <CircleAlert size={15} />}</span><div><strong>{check.component}{check.platform ? ` · ${check.platform}` : ''}</strong><p>{check.detail}</p>{check.remediation && <small>{check.remediation}</small>}</div><code>{check.duration_ms} ms</code></div>)}</div></section>)}</div>}
  </Page>
}

const blankMapping = (): FieldMapping => ({ source: '', target: '', transform: 'direct', required: false })
function Designer({ data, demo, run, notify }: WorkspaceProps) {
  const [routeName, setRouteName] = useState(data.routes[0]?.name || '')
  const route = data.routes.find(item => item.name === routeName) || data.routes[0]
  const [payload, setPayload] = useState('{\n  "name": "Ada Lovelace",\n  "email": " ADA@EXAMPLE.TEST ",\n  "status": "active"\n}')
  const [mappings, setMappings] = useState<FieldMapping[]>(route?.mappings?.length ? route.mappings : [{ source: 'email', target: 'email', transform: 'lower' }, { source: 'name', target: 'account_name', transform: 'trim', required: true }])
  const [preview, setPreview] = useState<Record<string, any> | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => { if (route && !data.routes.some(item => item.name === routeName)) setRouteName(route.name) }, [data.routes, route, routeName])
  function update(index: number, key: keyof FieldMapping, value: unknown) { setMappings(items => items.map((item, position) => position === index ? { ...item, [key]: value } : item)) }
  async function execute() {
    setBusy(true)
    try {
      const source = parse(payload)
      const clean = mappings.filter(item => item.source && item.target)
      if (demo) {
        const mapped: Record<string, unknown> = {}
        clean.forEach(item => { let value = source[item.source] ?? item.fallback; if (item.transform === 'lower') value = String(value).toLowerCase(); if (item.transform === 'upper') value = String(value).toUpperCase(); if (item.transform === 'trim') value = String(value).trim(); if (item.transform === 'constant') value = item.constant; mapped[item.target] = value })
        setPreview({ payload: mapped, missing: clean.filter(item => item.required && mapped[item.target] === undefined).map(item => item.target) })
        notify('Demo mapping preview generated')
      } else {
        const result = await run('/routes/preview', { payload: source, mappings: clean }, 'Mapping preview generated')
        setPreview(result)
      }
    } catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
    finally { setBusy(false) }
  }
  async function propose() {
    if (!route) return
    try { await run('/changes', { title: `Update mappings for ${route.name}`, environment: 'development', configuration: { routes: [{ ...route, mappings }] }, actor: '' }, 'Mapping change submitted for approval') }
    catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
  }
  return <Page eyebrow="DESIGN / ROUTES" title="Route & field-mapping designer" description="Compose declarative transformations, test real payloads, and submit mapping changes into governed promotion. No connector-supplied code is executed.">
    <ControlNotice demo={demo} /><div className="designer-layout"><aside className="route-list">{data.routes.map(item => <button className={route?.name === item.name ? 'selected' : ''} key={item.name} onClick={() => { setRouteName(item.name); setPreview(null) }}><Route size={16} /><span><strong>{item.name}</strong><small>{item.event_type}</small></span><ChevronRight size={15} /></button>)}</aside><section className="control-panel designer-main">{route && <><div className="route-flow"><div><small>SOURCE</small><strong>{route.source}</strong></div><ArrowRight size={20} /><div><small>EVENT</small><strong>{route.event_type}</strong></div><ArrowRight size={20} /><div><small>TARGET · {route.operation}</small><strong>{route.target}</strong></div></div><div className="mapping-head"><span>Source field</span><span>Transform</span><span>Target field</span><span>Required</span><span /></div>{mappings.map((mapping, index) => <div className="mapping-row" key={index}><input aria-label="Source field" value={mapping.source} onChange={event => update(index, 'source', event.target.value)} placeholder="source_field" /><select aria-label="Transformation" value={mapping.transform} onChange={event => update(index, 'transform', event.target.value)}>{['direct', 'trim', 'lower', 'upper', 'string', 'integer', 'number', 'boolean', 'iso_date', 'constant', 'lookup', 'coalesce'].map(value => <option key={value}>{value}</option>)}</select><input aria-label="Target field" value={mapping.target} onChange={event => update(index, 'target', event.target.value)} placeholder="target_field" /><input aria-label="Required" type="checkbox" checked={!!mapping.required} onChange={event => update(index, 'required', event.target.checked)} /><button className="icon-button" aria-label="Remove mapping" onClick={() => setMappings(items => items.filter((_, position) => position !== index))}><Trash2 size={15} /></button></div>)}<button className="text-button" onClick={() => setMappings(items => [...items, blankMapping()])}><Plus size={15} />Add mapping</button><div className="mapping-workbench"><JsonInput label="Sample source payload" value={payload} onChange={setPayload} /><div className="preview-result"><span>Verified mapping output</span><pre>{preview ? pretty(preview) : 'Run preview to inspect transformed fields.'}</pre></div></div><div className="setup-actions"><button className="secondary-button" onClick={() => void propose()}><GitBranch size={16} />Propose governed change</button><button className="primary-button" onClick={() => void execute()} disabled={busy}><WandSparkles size={16} />{busy ? 'Transforming…' : 'Preview mapping'}</button></div></>}</section></div>
  </Page>
}

function Studio({ bridge, client, demo, data, run, notify }: WorkspaceProps) {
  const [workflowId, setWorkflowId] = useState(bridge.workflows[0]?.workflow_id || '')
  const workflow = bridge.workflows.find(item => item.workflow_id === workflowId) || bridge.workflows[0]
  const [debug, setDebug] = useState<ControlRecord | null>(null)
  const [steps, setSteps] = useState(pretty(workflow?.steps || []))
  const [verify, setVerify] = useState(pretty(workflow?.verify || []))
  useEffect(() => { setSteps(pretty(workflow?.steps || [])); setVerify(pretty(workflow?.verify || [])); setDebug(null) }, [workflowId])
  async function inspect() {
    if (!workflow) return
    if (demo) { setDebug({ workflow_id: workflow.workflow_id, replay_count: workflow.successful_replays, required_successful_replays: workflow.required_successful_replays, diagnostics: [{ severity: 'passed', detail: 'All steps have semantic locators and fallbacks' }], steps: workflow.steps }); return }
    if (!client) return
    try { setDebug(await client.control(`/workflows/${encodeURIComponent(workflow.workflow_id)}/debug`)) }
    catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
  }
  async function revise() {
    try {
      const parsedSteps = JSON.parse(steps), parsedVerify = JSON.parse(verify)
      if (!Array.isArray(parsedSteps) || !Array.isArray(parsedVerify)) throw new Error('Steps and verification must be JSON arrays')
      await run(`/workflows/${encodeURIComponent(workflowId)}/revisions`, { steps: parsedSteps, verify: parsedVerify, actor: '' }, 'Immutable draft revision created')
    } catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
  }
  return <Page eyebrow="GOVERN / WORKFLOWS" title="Visual workflow debugger" description="Inspect replay evidence and step diagnostics, edit bounded browser instructions, and create immutable drafts without changing the active version." actions={<button className="secondary-button" onClick={() => void inspect()} disabled={!workflow}><Activity size={16} />Inspect evidence</button>}>
    <ControlNotice demo={demo} /><div className="control-toolbar"><label>Workflow<select value={workflowId} onChange={event => setWorkflowId(event.target.value)}>{bridge.workflows.map(item => <option value={item.workflow_id} key={item.workflow_id}>{item.platform} / {item.name} · v{item.version}</option>)}</select></label>{workflow && <Pill tone={workflow.status}>{workflow.status}</Pill>}</div>
    {!workflow ? <Empty title="No workflow versions" detail="Record or safely import a workflow before opening the debugger." /> : <div className="studio-grid"><section className="control-panel"><div className="section-heading"><div><h2>Step diagnostics</h2><p>{workflow.successful_replays}/{workflow.required_successful_replays} required successful replays</p></div><ClipboardCheck size={20} /></div>{debug ? <><div className="debug-metrics"><div><strong>{debug.steps?.length ?? 0}</strong><span>Recorded steps</span></div><div><strong>{debug.missing_locators?.length ?? 0}</strong><span>Missing locators</span></div><div><strong>{debug.missing_fallbacks?.length ?? 0}</strong><span>Missing fallbacks</span></div></div><pre className="evidence-block">{pretty(debug)}</pre></> : <Empty title="Evidence not loaded" detail="Inspect this workflow to retrieve replay and locator diagnostics." />}</section><section className="control-panel"><div className="section-heading"><div><h2>Draft revision</h2><p>Allowed actions and declarative values only</p></div><Pill>v{workflow.version + 1} draft</Pill></div><JsonInput label="Browser steps" value={steps} onChange={setSteps} rows={12} /><JsonInput label="Post-write verification" value={verify} onChange={setVerify} rows={7} /><button className="primary-button" onClick={() => void revise()}><Save size={16} />Create immutable draft</button></section></div>}
    {data.selectors.length > 0 && <section className="control-panel selector-panel"><div className="section-heading"><div><h2>Vision-assisted selector suggestions</h2><p>Acceptance creates a draft revision. Activation still requires the normal approval process.</p></div><Sparkles size={20} /></div>{data.selectors.map(item => <div className="record-row" key={item.suggestion_id}><div><strong>{item.workflow_id} · step {item.step_index}</strong><p>{item.strategy} · {(item.confidence * 100).toFixed(0)}% confidence</p><code>{pretty(item.proposed)}</code></div><Pill tone={item.status}>{item.status}</Pill>{item.status === 'proposed' && <div className="row-actions"><button className="secondary-button" onClick={() => void run(`/selectors/${item.suggestion_id}`, { decision: 'rejected', actor: '' }, 'Selector suggestion rejected')}><X size={15} />Reject</button><button className="primary-button" onClick={() => void run(`/selectors/${item.suggestion_id}`, { decision: 'accepted', actor: '' }, 'Approved suggestion converted to a draft')}><Check size={15} />Accept draft</button></div>}</div>)}</section>}
  </Page>
}

function RecoveryInbox({ data, run, notify, demo }: WorkspaceProps) {
  const [filter, setFilter] = useState('open')
  const [resolution, setResolution] = useState<Record<string, string>>({})
  const tasks = data.tasks.filter(item => filter === 'all' || item.status === filter || (filter === 'open' && item.status === 'assigned'))
  async function action(id: string, action: string) {
    try { await run(`/tasks/${id}`, { action, resolution: resolution[id] || '', actor: '' }, `Recovery task ${action}ed`) }
    catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
  }
  return <Page eyebrow="RECOVER / HUMAN QUEUE" title="Human recovery inbox" description="Own authentication, selector, conflict, document, and business exceptions with durable evidence and auditable resolution." actions={<label className="compact-select">Status<select value={filter} onChange={event => setFilter(event.target.value)}><option value="open">Open + assigned</option><option value="resolved">Resolved</option><option value="cancelled">Cancelled</option><option value="all">All</option></select></label>}>
    <ControlNotice demo={demo} /><div className="inbox-summary">{['authentication', 'selector', 'conflict', 'document', 'business'].map(kind => <div key={kind}><span>{kind}</span><strong>{data.tasks.filter(item => item.kind === kind && ['open', 'assigned'].includes(item.status)).length}</strong></div>)}</div>
    {!tasks.length ? <Empty title="Inbox clear" detail="No durable recovery tasks match this filter." /> : <div className="control-stack">{tasks.map(task => <article className="task-card" key={task.task_id}><div className="task-card-head"><div><Pill tone={task.kind}>{task.kind}</Pill><h2>{task.title}</h2><p>{task.platform || 'bridge'} · {task.route || 'no route'} · {time(task.created_at)}</p></div><Pill tone={task.status}>{task.status}</Pill></div><details><summary>Evidence and recovery context</summary><pre>{pretty(task.evidence)}</pre></details>{['open', 'assigned'].includes(task.status) && <div className="task-actions"><input aria-label="Resolution" placeholder="Resolution note (required for audit quality)" value={resolution[task.task_id] || ''} onChange={event => setResolution(values => ({ ...values, [task.task_id]: event.target.value }))} /><button className="secondary-button" onClick={() => void action(task.task_id, 'assign')}><UserCheck size={15} />Assign to me</button><button className="secondary-button" onClick={() => void action(task.task_id, 'cancel')}><X size={15} />Cancel</button><button className="primary-button" onClick={() => void action(task.task_id, 'resolve')}><CheckCircle2 size={15} />Resolve</button></div>}</article>)}</div>}
  </Page>
}

function LiveOperations({ data, client, demo, notify, refresh }: WorkspaceProps) {
  const [events, setEvents] = useState<LiveEvent[]>(data.events)
  const [streaming, setStreaming] = useState(false)
  const [paused, setPaused] = useState(false)
  const abort = useRef<AbortController | null>(null)
  const cursor = useRef(Math.max(0, ...data.events.map(item => item.sequence)))
  const pausedRef = useRef(false)
  useEffect(() => { pausedRef.current = paused }, [paused])
  const stop = useCallback(() => { abort.current?.abort(); abort.current = null; setStreaming(false) }, [])
  const start = useCallback(async () => {
    if (demo || !client || abort.current) return
    const controller = new AbortController(); abort.current = controller; setStreaming(true)
    try {
      await client.streamEvents(cursor.current, event => {
        cursor.current = Math.max(cursor.current, event.sequence)
        if (!pausedRef.current) setEvents(items => [event, ...items.filter(item => item.sequence !== event.sequence)].slice(0, 200))
      }, controller.signal)
      if (!controller.signal.aborted) notify('Live stream ended; reconnect to resume', 'error')
    } catch (error) { if (!controller.signal.aborted) notify(error instanceof Error ? error.message : String(error), 'error') }
    finally { if (abort.current === controller) abort.current = null; setStreaming(false) }
  }, [client, demo, notify])
  useEffect(() => { setEvents(data.events); cursor.current = Math.max(cursor.current, ...data.events.map(item => item.sequence)) }, [data.events])
  useEffect(() => () => stop(), [stop])
  return <Page eyebrow="OBSERVE / LIVE" title="Real-time operations console" description="Follow authenticated, ordered operational events. The durable PostgreSQL ledger remains the accounting authority; this stream is observational." actions={<div className="row-actions"><button className="icon-button" aria-label="Refresh history" onClick={() => void refresh()}><RefreshCw size={16} /></button><button className="secondary-button" onClick={() => setPaused(value => !value)}>{paused ? <Play size={15} /> : <Square size={15} />}{paused ? 'Resume display' : 'Pause display'}</button><button className={streaming ? 'secondary-button' : 'primary-button'} disabled={demo} onClick={() => streaming ? stop() : void start()}><Radio size={16} />{streaming ? 'Disconnect' : 'Connect live'}</button></div>}>
    <ControlNotice demo={demo} /><div className="live-status"><span className={`live-dot ${streaming ? 'active' : ''}`} /><strong>{demo ? 'Demonstration events' : streaming ? 'Authenticated stream connected' : 'Historical view'}</strong><span>Cursor {cursor.current}</span></div>
    {!events.length ? <Empty title="No operational events" detail="Start a listener or publish an event, then reconnect the stream." /> : <div className="event-feed">{events.map(event => <div className="event-line" key={event.sequence}><code>#{event.sequence}</code><span className="event-time">{time(event.occurred_at)}</span><Pill tone={event.event_type.includes('dead') || event.event_type.includes('retry') ? 'warning' : 'passed'}>{event.event_type}</Pill><div><strong>{event.platform || 'bridge'}{event.route ? ` · ${event.route}` : ''}</strong><p>{event.detail || event.reference_id || 'Operational state recorded'}</p></div></div>)}</div>}
  </Page>
}

function Notifications({ data, run, demo, notify }: WorkspaceProps) {
  const [form, setForm] = useState({ name: '', channel: 'webhook', destination: '', severity: 'warning', patterns: '*.dead_letter\n*.failed', secret_env: '', dedup_minutes: 15 })
  async function save(event: React.FormEvent) {
    event.preventDefault()
    try { await run('/notifications/rules', { rule_id: form.name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, ''), ...form, event_patterns: form.patterns.split('\n').map(item => item.trim()).filter(Boolean), enabled: true }, 'Notification rule saved') }
    catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
  }
  return <Page eyebrow="RESPOND / NOTIFICATIONS" title="Actionable notifications" description="Route deduplicated operational failures to allowlisted webhooks, Slack, Teams, or STARTTLS email and track every delivery." actions={<button className="secondary-button" disabled={demo} onClick={() => void run('/notifications/dispatch', {}, 'Pending notifications dispatched')}><Send size={16} />Dispatch pending</button>}>
    <ControlNotice demo={demo} /><div className="two-column"><form className="control-panel form-stack" onSubmit={event => void save(event)}><div className="section-heading"><div><h2>Notification rule</h2><p>Secrets remain in environment references</p></div><Bell size={20} /></div><label>Name<input required value={form.name} onChange={event => setForm({ ...form, name: event.target.value })} placeholder="Revenue route failures" /></label><div className="form-grid"><label>Channel<select value={form.channel} onChange={event => setForm({ ...form, channel: event.target.value })}>{['webhook', 'slack', 'teams', 'email'].map(item => <option key={item}>{item}</option>)}</select></label><label>Severity<select value={form.severity} onChange={event => setForm({ ...form, severity: event.target.value })}>{['info', 'warning', 'critical'].map(item => <option key={item}>{item}</option>)}</select></label></div><label>Destination<input required type={form.channel === 'email' ? 'email' : 'text'} value={form.destination} onChange={event => setForm({ ...form, destination: event.target.value })} placeholder={form.channel === 'email' ? 'ops@example.com' : 'https://ops.example.com/hooks/bridge'} /></label><label>Secret environment reference<input value={form.secret_env} onChange={event => setForm({ ...form, secret_env: event.target.value })} placeholder="BRIDGE_SLACK_WEBHOOK" /></label><label>Event patterns<textarea rows={3} value={form.patterns} onChange={event => setForm({ ...form, patterns: event.target.value })} /></label><label>Deduplication minutes<input type="number" min={1} max={1440} value={form.dedup_minutes} onChange={event => setForm({ ...form, dedup_minutes: Number(event.target.value) })} /></label><button className="primary-button" type="submit"><Plus size={16} />Save rule</button></form><section className="control-panel"><div className="section-heading"><div><h2>Rules & delivery evidence</h2><p>{data.rules.length} rules · {data.deliveries.length} deliveries</p></div></div>{data.rules.map(rule => <div className="record-row" key={rule.rule_id}><div><strong>{rule.name}</strong><p>{rule.channel} · {rule.severity} · {rule.event_patterns.join(', ')}</p><code>{rule.destination}</code></div><Pill tone={rule.enabled ? 'passed' : ''}>{rule.enabled ? 'enabled' : 'disabled'}</Pill></div>)}{data.deliveries.map(delivery => <div className="record-row" key={delivery.delivery_id}><div><strong>{delivery.event_type}</strong><p>{delivery.rule_id} · {delivery.attempts} attempts</p></div><Pill tone={delivery.status}>{delivery.status}</Pill></div>)}{!data.rules.length && !data.deliveries.length && <Empty title="No notification rules" detail="Create the first actionable alert route." />}</section></div>
  </Page>
}

function Catalog({ data, run, demo, notify }: WorkspaceProps) {
  const [tab, setTab] = useState<'connectors' | 'templates'>('connectors')
  const [manifest, setManifest] = useState(pretty({ connector_id: 'acme-ledger', name: 'ACME Ledger', version: '1.0.0', api_version: 'v1', kind: 'bidirectional', modes: ['outbox', 'file'], capabilities: ['poll', 'upsert'], config_schema: {}, secret_references: ['ACME_TOKEN_ENV'], isolation: 'process', entry_point: 'acme_bridge.connector:AcmeConnector', enabled: true }))
  const [template, setTemplate] = useState(pretty({ template_id: 'database-upsert', name: 'Database poll to verified UI upsert', category: 'route', version: '1.0.0', description: 'Keyset polling with idempotent verified browser write.', configuration: { source_mode: 'database', target_mode: 'playwright' }, approved: false }))
  async function save() {
    try { const isConnector = tab === 'connectors'; await run(isConnector ? '/connectors' : '/templates', parse(isConnector ? manifest : template), `${isConnector ? 'Connector manifest' : 'Integration template'} registered`) }
    catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
  }
  const items = tab === 'connectors' ? data.connectors : data.templates
  return <Page eyebrow="EXTEND / VERSIONED SDK" title="Connector & template catalog" description="Register versioned v1 connector manifests and reusable route, workflow, and connector templates. Registration stores metadata only; it never imports submitted code.">
    <ControlNotice demo={demo} /><div className="segmented"><button className={tab === 'connectors' ? 'active' : ''} onClick={() => setTab('connectors')}>Connectors · {data.connectors.length}</button><button className={tab === 'templates' ? 'active' : ''} onClick={() => setTab('templates')}>Templates · {data.templates.length}</button></div><div className="two-column"><section className="control-panel"><div className="catalog-grid">{items.map(item => <article className="catalog-card" key={item.connector_id || item.template_id}><div><Pill>{item.api_version || item.category}</Pill><Pill tone={item.approved || item.enabled ? 'passed' : ''}>{item.approved ? 'approved' : item.enabled ? 'enabled' : 'draft'}</Pill></div><h2>{item.name}</h2><p>{item.description || item.capabilities?.join(' · ') || 'Reusable integration asset'}</p><footer><code>v{item.version}</code><span>{item.modes?.join(', ') || item.configuration?.source_mode || 'declarative'}</span></footer></article>)}</div>{!items.length && <Empty title={`No ${tab}`} detail={`Register the first ${tab === 'connectors' ? 'connector manifest' : 'integration template'} using the editor.`} />}</section><section className="control-panel form-stack"><div className="section-heading"><div><h2>Register {tab === 'connectors' ? 'a connector' : 'a template'}</h2><p>Versioned JSON metadata</p></div><CloudCog size={20} /></div><JsonInput label={tab === 'connectors' ? 'Connector manifest' : 'Integration template'} value={tab === 'connectors' ? manifest : template} onChange={tab === 'connectors' ? setManifest : setTemplate} rows={20} /><button className="primary-button" disabled={demo} onClick={() => void save()}><Save size={16} />Register metadata</button></section></div>
  </Page>
}

const captureExamples: Record<string, object> = {
  outbox: { mode: 'outbox', poll_interval_seconds: 1, query: 'SELECT id, event_type, aggregate_id, version, payload FROM outbox WHERE published_at IS NULL ORDER BY id' },
  database: { mode: 'database', poll_interval_seconds: 2, max_poll_interval_seconds: 30, table: 'records', record_id_field: 'id', version_field: 'updated_at' },
  cdc: { mode: 'cdc', event_type: 'record.changed', delete_event_type: 'record.deleted', record_id_field: 'id' },
  file: { mode: 'file', root: '/var/lib/bridge/drop', pattern: '*.jsonl', processed_dir: '/var/lib/bridge/processed' },
  playwright: { mode: 'playwright', poll_interval_seconds: 2, max_poll_interval_seconds: 30, adaptive_polling: true },
}
function Capture({ bridge, demo, notify }: WorkspaceProps) {
  const [mode, setMode] = useState('outbox')
  const modes = bridge.capabilities.capture_modes || ['playwright', 'outbox', 'database', 'cdc', 'file', 'simulated']
  const example = pretty(captureExamples[mode] || { mode })
  return <Page eyebrow="CAPTURE / LISTENERS" title="Capture & listener setup" description="Configure outbox, CDC/Debezium, keyset database polling, acknowledgment-safe file drops, and adaptive UI polling per platform.">
    <ControlNotice demo={demo} /><div className="capture-grid">{modes.map(item => <button key={item} className={mode === item ? 'selected' : ''} onClick={() => setMode(item)}><Radio size={17} /><strong>{item.toUpperCase()}</strong><span>{item === 'cdc' ? 'Native Debezium envelope intake' : item === 'file' ? 'Bounded batches and safe acknowledgment' : item === 'playwright' ? 'Adaptive empty/failure backoff' : 'Durable source capture'}</span></button>)}</div><div className="two-column"><section className="control-panel"><div className="section-heading"><div><h2>{mode} source blueprint</h2><p>Merge into the platform source configuration and validate before deployment</p></div><button className="icon-button" aria-label="Copy source blueprint" onClick={() => void copy(example, notify)}><Copy size={16} /></button></div><pre className="config-preview">{example}</pre><div className="setup-note"><ShieldCheck size={18} /><p>Keep source identity and versions deterministic. UI deletion detection is not reliable; use CDC or an explicit source event for deletion.</p></div></section><section className="control-panel"><div className="section-heading"><div><h2>Debezium HTTP sink</h2><p>Authenticated intake, no query-string credentials</p></div></div><pre className="config-preview">{pretty({ 'http.url': 'https://bridge.example.com/api/v1/cdc/custom_app', 'http.headers': 'X-API-Key:${secrets:bridge:api_key}', 'http.method': 'POST' })}</pre><p className="muted-copy">The bridge translates <code>before</code>, <code>after</code>, <code>op</code>, and source metadata into deterministic events. Deletes require an explicit configured delete event type.</p></section></div>
  </Page>
}

function Reconciliation({ data, run, notify }: WorkspaceProps) {
  const [route, setRoute] = useState(data.routes[0]?.name || '')
  const [limit, setLimit] = useState(100)
  const [merged, setMerged] = useState<Record<string, string>>({})
  async function decision(id: string, value: string, source?: object) {
    try { await run(`/reconciliation/findings/${id}`, { decision: value, merged: value === 'merge' ? parse(merged[id] || pretty(source)) : null, actor: '' }, `Finding resolution: ${value.replace('_', ' ')}`) }
    catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
  }
  return <Page eyebrow="VERIFY / RECONCILIATION" title="Reconciliation & conflict resolution" description="Compare source snapshots and target state, surface field mismatches or missing records, and explicitly decide which side wins." actions={<button className="primary-button" disabled={!route} onClick={() => void run('/reconciliation/runs', { route, limit, actor: '' }, 'Reconciliation run completed')}><RefreshCw size={16} />Run comparison</button>}>
    <div className="control-toolbar"><label>Route<select value={route} onChange={event => setRoute(event.target.value)}>{data.routes.map(item => <option value={item.name} key={item.name}>{item.name}</option>)}</select></label><label>Maximum records<input type="number" min={1} max={1000} value={limit} onChange={event => setLimit(Number(event.target.value))} /></label><span>{data.overview.open_findings || 0} open findings</span></div><div className="run-strip">{data.runs.map(item => <div key={item.run_id}><strong>{item.route}</strong><span>{item.scanned} scanned · {item.findings} findings</span><Pill tone={item.status}>{item.status}</Pill></div>)}</div>{!data.findings.length ? <Empty title="No reconciliation findings" detail="Run a comparison after source and target snapshots are available." /> : <div className="control-stack">{data.findings.map(finding => <article className="control-panel" key={finding.finding_id}><div className="section-heading"><div><Pill tone="warning">{finding.kind.replaceAll('_', ' ')}</Pill><h2>{finding.source_record_id}</h2><p>{finding.route} · target {finding.target_record_id || 'not mapped'}</p></div><Pill tone={finding.status}>{finding.status}</Pill></div><div className="diff-grid"><div><span>Source</span><pre>{pretty(finding.source)}</pre></div><div><span>Target</span><pre>{pretty(finding.target)}</pre></div></div>{finding.status === 'open' && <><JsonInput label="Merged fields (used only for merge)" value={merged[finding.finding_id] || pretty(finding.source)} onChange={value => setMerged(values => ({ ...values, [finding.finding_id]: value }))} rows={4} /><div className="row-actions"><button className="secondary-button" onClick={() => void decision(finding.finding_id, 'ignore')}>Ignore</button><button className="secondary-button" onClick={() => void decision(finding.finding_id, 'merge', finding.source)}>Publish merge</button><button className="secondary-button" onClick={() => void decision(finding.finding_id, 'source_wins')}>Source wins</button><button className="primary-button" onClick={() => void decision(finding.finding_id, 'target_wins')}>Target wins</button></div></>}</article>)}</div>}
  </Page>
}

function Sessions({ data, run, notify }: WorkspaceProps) {
  const [form, setForm] = useState({ platform: 'salesforce', worker_pool: 'default', provider: 'environment', credential_reference: '', storage_reference: '', sticky_worker: '' })
  async function save(event: React.FormEvent) { event.preventDefault(); try { await run('/sessions', form, 'Managed browser session registered') } catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') } }
  return <Page eyebrow="CONNECT / SESSIONS & SECRETS" title="Managed browser sessions" description="Bind browser state to worker pools and resolve credentials at execution time from environment, Kubernetes, Vault, or OpenBao references.">
    <div className="two-column"><form className="control-panel form-stack" onSubmit={event => void save(event)}><div className="section-heading"><div><h2>Register session</h2><p>Never paste credentials or storage state here</p></div><ShieldCheck size={20} /></div><label>Platform<input value={form.platform} onChange={event => setForm({ ...form, platform: event.target.value })} required /></label><label>Worker pool<input value={form.worker_pool} onChange={event => setForm({ ...form, worker_pool: event.target.value })} required /></label><label>Secret provider<select value={form.provider} onChange={event => setForm({ ...form, provider: event.target.value })}>{['environment', 'kubernetes', 'vault', 'openbao'].map(item => <option key={item}>{item}</option>)}</select></label><label>Credential reference<input value={form.credential_reference} onChange={event => setForm({ ...form, credential_reference: event.target.value })} placeholder="legacy/salesforce/integration" /></label><label>Storage-state reference<input value={form.storage_reference} onChange={event => setForm({ ...form, storage_reference: event.target.value })} placeholder="sessions/salesforce" /></label><label>Sticky worker (optional)<input value={form.sticky_worker} onChange={event => setForm({ ...form, sticky_worker: event.target.value })} /></label><button className="primary-button" type="submit"><Plus size={16} />Register session</button></form><section className="control-panel"><div className="section-heading"><div><h2>Session health</h2><p>{data.sessions.length} managed sessions</p></div></div>{data.sessions.map(session => <div className="session-card" key={session.session_id}><div><strong>{session.platform}</strong><Pill tone={session.state}>{session.state}</Pill></div><p>{session.provider} · {session.worker_pool} · generation {session.generation}</p><code>{session.credential_reference || 'No credential reference'}</code><div className="row-actions">{session.state !== 'healthy' && <button className="secondary-button" onClick={() => void run(`/sessions/${session.session_id}`, { state: 'healthy', detail: 'Attended recovery completed and connectivity verified', actor: '' }, 'Session marked healthy')}><Check size={15} />Mark recovered</button>}{session.state !== 'quarantined' && <button className="secondary-button" onClick={() => void run(`/sessions/${session.session_id}`, { state: 'quarantined', detail: 'Operator quarantined session', actor: '' }, 'Session quarantined')}>Quarantine</button>}{session.state !== 'revoked' && <button className="danger-button" onClick={() => void run(`/sessions/${session.session_id}`, { state: 'revoked', detail: 'Operator revoked session', actor: '' }, 'Session revoked')}>Revoke</button>}</div></div>)}{!data.sessions.length && <Empty title="No managed sessions" detail="Register references after provisioning least-privilege integration accounts." />}</section></div>
  </Page>
}

function Promotion({ data, run, demo, notify }: WorkspaceProps) {
  const [title, setTitle] = useState('')
  const [environment, setEnvironment] = useState('development')
  const [configuration, setConfiguration] = useState(pretty({ processing: { max_attempts: 6 }, sources: { custom_app: { mode: 'database', poll_interval_seconds: 2 } } }))
  async function create(event: React.FormEvent) { event.preventDefault(); try { await run('/changes', { title, environment, configuration: parse(configuration), actor: '' }, 'Configuration change validated and stored') } catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') } }
  return <Page eyebrow="RELEASE / GIT-BACKED CONTROL" title="Configuration promotion" description="Validate typed configuration, reject embedded secrets, generate immutable artifacts, and preserve separation of duties through approval and activation.">
    <ControlNotice demo={demo} /><div className="two-column"><form className="control-panel form-stack" onSubmit={event => void create(event)}><div className="section-heading"><div><h2>Propose configuration</h2><p>References are allowed; embedded secrets are rejected</p></div><GitBranch size={20} /></div><label>Change title<input required value={title} onChange={event => setTitle(event.target.value)} placeholder="Promote database listener to staging" /></label><label>Environment<select value={environment} onChange={event => setEnvironment(event.target.value)}>{['development', 'staging', 'production'].map(item => <option key={item}>{item}</option>)}</select></label><JsonInput label="Typed bridge configuration" value={configuration} onChange={setConfiguration} rows={17} /><button className="primary-button" type="submit" disabled={demo}><GitBranch size={16} />Validate & create change</button></form><section className="control-panel"><div className="section-heading"><div><h2>Change queue</h2><p>Approver cannot activate their own change</p></div></div>{data.changes.map(change => <article className="change-card" key={change.change_id}><div className="section-heading"><div><h2>{change.title}</h2><p>{change.environment} · {change.created_by}</p></div><Pill tone={change.status}>{change.status}</Pill></div><code>SHA-256 {change.sha256}</code>{change.diff && <pre>{change.diff}</pre>}{change.git_commit && <p>Git commit <code>{change.git_commit}</code></p>}<div className="row-actions">{['draft', 'validated'].includes(change.status) && <button className="secondary-button" disabled={demo} onClick={() => void run(`/changes/${change.change_id}/approve`, {}, 'Configuration change approved')}><Check size={15} />Approve</button>}{change.status === 'approved' && <button className="primary-button" disabled={demo} onClick={() => void run(`/changes/${change.change_id}/activate`, {}, 'Configuration artifact activated')}><Play size={15} />Activate</button>}</div></article>)}{!data.changes.length && <Empty title="No configuration changes" detail="Create a typed change to start the approval workflow." />}</section></div>
  </Page>
}

function Documents({ data, run, demo, notify }: WorkspaceProps) {
  const [selected, setSelected] = useState(data.documents[0]?.review_id || '')
  const document = data.documents.find(item => item.review_id === selected) || data.documents[0]
  const [fields, setFields] = useState('')
  const [resolution, setResolution] = useState('')
  useEffect(() => { setFields(pretty(document?.corrected_fields && Object.keys(document.corrected_fields).length ? document.corrected_fields : document?.fields)) }, [document?.review_id])
  async function action(action: string, body: object) { try { await run(`/documents/${document.review_id}/${action}`, body, `Document ${action} action completed`) } catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') } }
  return <Page eyebrow="REVIEW / DOCUMENT AI" title="Document validation workspace" description="Correct low-confidence Docling, PaddleOCR, and VLM fields with provenance. Approval publishes a deterministic result event; rejection keeps it unpublished.">
    <ControlNotice demo={demo} /><div className="document-layout"><aside className="route-list">{data.documents.map(item => <button key={item.review_id} className={document?.review_id === item.review_id ? 'selected' : ''} onClick={() => setSelected(item.review_id)}><FileCheck2 size={16} /><span><strong>{item.document_id}</strong><small>{item.status} · {(item.confidence * 100).toFixed(0)}% confidence</small></span><ChevronRight size={15} /></button>)}</aside><section className="control-panel">{!document ? <Empty title="No document reviews" detail="Low-confidence document results will be held here before publication." /> : <><div className="section-heading"><div><h2>{document.document_id}</h2><p>{document.source} · {document.page_count} pages · {document.engines.join(' → ')}</p></div><Pill tone={document.status}>{document.status}</Pill></div><div className="document-facts"><div><span>Confidence</span><strong>{(document.confidence * 100).toFixed(1)}%</strong></div><div><span>Source record</span><strong>{document.source_record_id || '—'}</strong></div><div><span>SHA-256</span><strong>{document.sha256 ? `${document.sha256.slice(0, 12)}…` : '—'}</strong></div></div><JsonInput label="Reviewed fields" value={fields} onChange={setFields} rows={12} /><details><summary>Extracted fields and provenance</summary><pre>{pretty({ fields: document.fields, provenance: document.provenance, source_summary: document.source_summary })}</pre></details>{['pending', 'corrected'].includes(document.status) && <><div className="row-actions"><button className="secondary-button" disabled={demo} onClick={() => void action('correct', { fields: parse(fields), actor: '' })}><Save size={15} />Save corrections</button><button className="primary-button" disabled={demo} onClick={() => void action('approve', { publish: true, actor: '' })}><Check size={15} />Approve & publish</button></div><div className="reject-row"><input aria-label="Document rejection reason" placeholder="Rejection reason" value={resolution} onChange={event => setResolution(event.target.value)} /><button className="danger-button" disabled={demo || !resolution} onClick={() => void action('reject', { resolution, actor: '' })}>Reject without publishing</button></div></>}</>}</section></div>
  </Page>
}

function Adapters({ bridge, demo, notify }: WorkspaceProps) {
  const robotPlatforms = bridge.platforms.filter(item => bridge.capabilities.robot_modes?.includes(item.target_connector || ''))
  const command = 'python examples/robots/vendor_worker.py'
  return <Page eyebrow="EXECUTE / ROBOT ADAPTERS" title="Desktop & commercial-RPA adapters" description="Operate OpenRPA, UiPath, Automation Anywhere, desktop, virtual-application, and mainframe targets through the same durable, isolated robot-job contract.">
    <ControlNotice demo={demo} /><div className="adapter-grid">{['OpenRPA', 'UiPath Orchestrator', 'Automation Anywhere', 'Desktop / virtual app', 'Mainframe', 'Packaged application'].map((name, index) => <article key={name}><Bot size={20} /><Pill tone="passed">durable job API</Pill><h2>{name}</h2><p>{index < 3 ? 'Vendor robot executes the recording; the bridge verifies target_record_id before completion.' : 'Isolated worker claims bounded jobs and returns verified target output or a retry outcome.'}</p><code>{bridge.capabilities.robot_modes?.[index] || 'playwright'}</code></article>)}</div><div className="two-column"><section className="control-panel"><div className="section-heading"><div><h2>Registered robot targets</h2><p>Per-platform concurrency and worker-pool isolation</p></div></div>{robotPlatforms.map(platform => <div className="record-row" key={platform.name}><div><strong>{platform.name}</strong><p>{platform.target_connector} · {platform.worker_pool} · concurrency {platform.max_concurrency}</p></div><Pill tone={platform.circuit?.state === 'closed' ? 'passed' : 'warning'}>{platform.circuit?.state || 'unknown'}</Pill></div>)}{!robotPlatforms.length && <Empty title="No robot targets registered" detail="Assign a robot target mode through validated setup configuration." />}</section><section className="control-panel"><div className="section-heading"><div><h2>Isolated vendor worker</h2><p>Credentials come only from environment variables</p></div><button className="icon-button" aria-label="Copy worker command" onClick={() => void copy(command, notify)}><Copy size={16} /></button></div><pre className="config-preview">{command}</pre><p className="muted-copy">The worker claims authenticated jobs, dispatches to UiPath or Automation Anywhere, and completes only after verified vendor output. CAPTCHA and MFA remain attended recovery tasks.</p><button className="secondary-button" onClick={() => void copy('BRIDGE_URL=https://bridge.example.com\nBRIDGE_API_KEY=replace-from-secret-manager\nUIPATH_BASE_URL=https://orchestrator.example.com\nUIPATH_TOKEN=replace-from-secret-manager', notify)}><Copy size={15} />Copy environment template</button></section></div>
  </Page>
}
