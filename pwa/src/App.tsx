import { useCallback, useEffect, useState } from 'react'
import {
  Activity, ArrowDownLeft, ArrowRight, BookOpen, Check, CheckCircle2,
  ChevronRight, CircleAlert, Clock3, CloudDownload, Code2, FileClock, GitBranch,
  KeyRound, LoaderCircle, LockKeyhole, Menu, Network, Plus, RefreshCw,
  RotateCcw, Search, ServerCog, Settings2, ShieldCheck, Unplug, Upload, X, Zap,
  Bell, BookOpenCheck, Bot, ClipboardCheck, FileCheck2, Inbox, ListChecks, LogIn,
  LogOut, Play, Radio, Route, ScanSearch, SlidersHorizontal, UserRound,
} from 'lucide-react'
import { BridgeClient, demoControl, demoData, type AuthUser, type BridgeData, type ControlData, type Platform, type Workflow } from '@/lib/bridge-api'
import ControlWorkspace, { openRouteInDesigner, type ControlView } from './ControlWorkspaces'
import BrowserRecorder from './Recorder'
import './App.css'
import { loadPeople, who } from './lib/people'

type View = 'overview' | 'setup' | 'platforms' | 'workflows' | 'recovery' | ControlView
type Toast = { message: string; tone: 'success' | 'error' }

const nav: Array<{ id: View; label: string; icon: typeof Activity; detail: string }> = [
  { id: 'overview', label: 'Overview', icon: Activity, detail: 'Live operating picture' },
  { id: 'setup', label: 'Setup', icon: Settings2, detail: 'Validate and export config' },
  { id: 'platforms', label: 'Platforms', icon: Network, detail: 'Connectors and circuits' },
  { id: 'workflows', label: 'Workflows', icon: GitBranch, detail: 'Record, validate, release' },
  { id: 'recovery', label: 'Recovery', icon: FileClock, detail: 'Inspect and replay events' },
]

const controlNav: Array<{ id: ControlView; label: string; icon: typeof Activity; detail: string }> = [
  { id: 'preflight', label: 'Preflight', icon: ClipboardCheck, detail: 'Connection assurance' },
  { id: 'designer', label: 'Route designer', icon: Route, detail: 'Mappings and previews' },
  { id: 'studio', label: 'Workflow studio', icon: ScanSearch, detail: 'Debug and revise' },
  { id: 'inbox', label: 'Human inbox', icon: Inbox, detail: 'Owned recovery tasks' },
  { id: 'live', label: 'Live operations', icon: Radio, detail: 'Authenticated event stream' },
  { id: 'notifications', label: 'Notifications', icon: Bell, detail: 'Rules and deliveries' },
  { id: 'actions', label: 'Event actions', icon: Zap, detail: 'Business triggers and recovery' },
  { id: 'catalog', label: 'Connector catalog', icon: BookOpenCheck, detail: 'SDK manifests and templates' },
  { id: 'capture', label: 'Capture setup', icon: SlidersHorizontal, detail: 'CDC, outbox, files, polling' },
  { id: 'reconciliation', label: 'Reconciliation', icon: ListChecks, detail: 'Resolve field conflicts' },
  { id: 'sessions', label: 'Sessions & secrets', icon: ShieldCheck, detail: 'Managed browser state' },
  { id: 'promotion', label: 'Promotion', icon: GitBranch, detail: 'Git-backed approvals' },
  { id: 'documents', label: 'Document intelligence', icon: FileCheck2, detail: 'Jobs, evidence, and client policies' },
  { id: 'adapters', label: 'Robot adapters', icon: Bot, detail: 'Desktop and vendor robots' },
]
const controlViews = new Set<View>(controlNav.map(item => item.id))
const AUTO_REFRESH_MS = 10_000
// Only a breaker the bridge reports as open or half-open needs attention; a missing state is unknown, not open.
const isOpenCircuit = (state?: string) => state === 'open' || state === 'half_open'

const statusLabels: Record<Workflow['status'], string> = {
  draft: 'Draft', validated: 'Replay validated', approved: 'Approved', canary: 'Canary', active: 'Active', retired: 'Retired',
}

function formatTime(value?: string) {
  if (!value) return '—'
  return new Intl.DateTimeFormat('en', { month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit' }).format(new Date(value))
}

function StatusDot({ state = 'closed' }: { state?: string }) {
  return <span className={`status-dot ${state}`} aria-hidden="true" />
}

function Badge({ children, tone = 'neutral' }: { children: React.ReactNode; tone?: string }) {
  return <span className={`badge badge-${tone}`}>{children}</span>
}

function App() {
  const [view, setView] = useState<View>('overview')
  const [client, setClient] = useState<BridgeClient | null>(null)
  const [data, setData] = useState<BridgeData | null>(null)
  const [control, setControl] = useState<ControlData>(() => demoControl())
  const [user, setUser] = useState<AuthUser | null>(null)
  const [demo, setDemo] = useState(false)
  const [baseUrl, setBaseUrl] = useState(window.location.origin)
  const [apiKey, setApiKey] = useState('')
  const [connecting, setConnecting] = useState(false)
  const [connectError, setConnectError] = useState('')
  const [loading, setLoading] = useState(false)
  const [toast, setToast] = useState<Toast | null>(null)
  const [mobileNav, setMobileNav] = useState(false)
  const [actor, setActor] = useState('console-operator')

  const notify = useCallback((message: string, tone: Toast['tone'] = 'success') => {
    setToast({ message, tone })
    window.setTimeout(() => setToast(null), 4200)
  }, [])

  const refresh = useCallback(async (activeClient = client) => {
    if (demo) return
    if (!activeClient) return
    setLoading(true)
    try {
      setData(await activeClient.load())
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Unable to refresh', 'error')
    } finally {
      setLoading(false)
    }
  }, [client, demo, notify])

  const refreshControl = useCallback(async (activeClient = client) => {
    if (demo || !activeClient) return
    try { setControl(await activeClient.loadControl()) }
    catch (error) { notify(error instanceof Error ? error.message : 'Unable to refresh control plane', 'error') }
  }, [client, demo, notify])

  useEffect(() => { void refresh() }, [refresh])
  useEffect(() => { if (controlViews.has(view)) void refreshControl() }, [refreshControl, view])
  // Keep the picture current without the refresh button: quietly reload every 10 s while the tab is visible.
  useEffect(() => {
    if (demo || !client) return
    let busy = false
    const tick = async () => {
      if (busy || document.visibilityState !== 'visible') return
      busy = true
      try {
        const reads: Promise<unknown>[] = [client.load().then(setData)]
        if (controlViews.has(view)) reads.push(client.loadControl().then(setControl))
        await Promise.all(reads)
      } catch { /* a missed background refresh is retried on the next tick; the refresh button still reports errors */ }
      finally { busy = false }
    }
    const timer = window.setInterval(() => { void tick() }, AUTO_REFRESH_MS)
    const onVisible = () => { if (document.visibilityState === 'visible') void tick() }
    document.addEventListener('visibilitychange', onVisible)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisible) }
  }, [client, demo, view])

  async function establish(next: BridgeClient) {
    const identity = await next.me()
    const [nextData, nextControl] = await Promise.all([next.load(), next.loadControl(), loadPeople(next)])
    setClient(next)
    setUser(identity)
    setData(nextData)
    setControl(nextControl)
    setActor(identity.auth_type === 'api_key' ? actor : identity.subject)
    setDemo(false)
    setApiKey('')
  }

  async function connect(event: React.FormEvent) {
    event.preventDefault()
    setConnecting(true)
    setConnectError('')
    try {
      await establish(new BridgeClient(baseUrl, apiKey))
    } catch (error) {
      setConnectError(error instanceof Error ? error.message : 'Connection failed')
    } finally {
      setConnecting(false)
    }
  }

  async function startSSO() {
    setConnecting(true)
    setConnectError('')
    const next = new BridgeClient(baseUrl)
    try {
      try { await establish(next) }
      catch (error) {
        if (error instanceof Error && !error.message.startsWith('401:')) throw error
        await next.oidcLogin()
      }
    } catch (error) {
      setConnectError(error instanceof Error ? error.message : 'OIDC sign-in failed')
      setConnecting(false)
    }
  }

  useEffect(() => {
    if (data || apiKey) return
    const next = new BridgeClient(baseUrl)
    setConnecting(true)
    next.me().then(() => establish(next)).catch(() => undefined).finally(() => setConnecting(false))
    // Restore an existing OIDC cookie without persisting credentials.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  function startDemo() {
    setDemo(true)
    setData(demoData)
    setControl(demoControl(demoData.routes))
    setUser({ subject: 'demo-operator', roles: ['admin'], auth_type: 'demo' })
    setClient(null)
  }

  function disconnect() {
    setClient(null)
    setData(null)
    setControl(demoControl())
    setUser(null)
    setDemo(false)
    setApiKey('')
  }

  async function signOut() {
    try { if (client && !demo) await client.logout() }
    catch (error) { notify(error instanceof Error ? error.message : 'Sign-out failed', 'error') }
    finally { disconnect() }
  }

  async function action(path: string, body: unknown, success: string) {
    if (demo) {
      notify(`Demo only: ${success.toLowerCase()}`)
      return null
    }
    if (!client) return null
    try {
      const result = await client.request<Record<string, unknown>>(path, { method: 'POST', body: JSON.stringify(body) })
      notify(success)
      await refresh()
      return result
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Action failed', 'error')
      return null
    }
  }

  if (!data) {
    return <ConnectionScreen {...{ baseUrl, setBaseUrl, apiKey, setApiKey, connecting, connectError, connect, startDemo, startSSO }} />
  }

  const openCircuits = data.platforms.filter((item) => isOpenCircuit(item.circuit?.state)).length

  return (
    <div className="app-shell">
      <aside className={`sidebar ${mobileNav ? 'mobile-open' : ''}`}>
        <div className="brand">
          <div className="brand-mark" aria-hidden="true"><span /><span /><span /></div>
          <div><strong>BRIDGE</strong><span>CONTROL</span></div>
          <button className="icon-button mobile-close" onClick={() => setMobileNav(false)} aria-label="Close navigation"><X size={20} /></button>
        </div>
        <div className="environment"><StatusDot state={openCircuits ? 'half_open' : 'closed'} /><span>{demo ? 'DEMONSTRATION' : 'PRODUCTION LINK'}</span><small>v{data.capabilities.version}</small></div>
        <nav aria-label="Primary navigation">
          <p className="nav-label">Workspace</p>
          {nav.map((item) => <button key={item.id} className={view === item.id ? 'active' : ''} onClick={() => { setView(item.id); setMobileNav(false) }}><item.icon size={17} /><span>{item.label}</span><ChevronRight size={14} /></button>)}
          <p className="nav-label">Control plane</p>
          {controlNav.map((item) => <button key={item.id} className={view === item.id ? 'active' : ''} onClick={() => { setView(item.id); setMobileNav(false) }}><item.icon size={17} /><span>{item.label}</span><ChevronRight size={14} /></button>)}
        </nav>
        <div className="sidebar-bottom">
          <div className="operator-label">{user?.auth_type === 'api_key' ? 'Operator identity' : 'Authenticated identity'}</div>
          <label><span className="sr-only">Operator identity</span><input value={user && user.auth_type !== 'api_key' ? (user.name || who(actor)) : actor} onChange={(event) => setActor(event.target.value)} readOnly={!!user && user.auth_type !== 'api_key'} minLength={1} maxLength={200} /></label>
          {user && <div className="role-list"><UserRound size={13} />{user.roles.join(' · ')}</div>}
          <p>OIDC subjects are authoritative. API-key actor labels remain compatible with existing audits.</p>
          <button className="disconnect" onClick={() => void signOut()}>{user?.auth_type === 'api_key' ? <Unplug size={15} /> : <LogOut size={15} />}{user?.auth_type === 'api_key' ? 'Disconnect' : 'Sign out'}</button>
        </div>
      </aside>
      {mobileNav && <button className="nav-backdrop" aria-label="Close navigation" onClick={() => setMobileNav(false)} />}
      <main>
        <header className="topbar">
          <button className="icon-button menu-button" onClick={() => setMobileNav(true)} aria-label="Open navigation"><Menu size={21} /></button>
          <div className="breadcrumb"><span>Bridge Control</span><ChevronRight size={13} /><strong>{[...nav, ...controlNav].find((item) => item.id === view)?.label}</strong></div>
          <div className="topbar-actions">
            <span className="live-indicator"><StatusDot />{demo ? 'DEMO DATA' : 'API CONNECTED'}</span>
            <button className="icon-button" onClick={() => { void refresh(); if (controlViews.has(view)) void refreshControl() }} disabled={loading || demo} aria-label="Refresh data"><RefreshCw size={17} className={loading ? 'spin' : ''} /></button>
          </div>
        </header>
        {demo && <div className="demo-banner"><CircleAlert size={15} /><span>Demonstration data — actions are local previews, not production changes.</span><button onClick={disconnect}>Connect live API<ArrowRight size={14} /></button></div>}
        <div className="page-content">
          {view === 'overview' && <Overview data={data} setView={setView} />}
          {view === 'setup' && <Setup data={data} client={client} demo={demo} notify={notify} />}
          {view === 'platforms' && <Platforms data={data} actor={actor} action={action} />}
          {view === 'workflows' && <Workflows data={data} actor={actor} action={action} demo={demo} client={client} onChanged={() => void refresh()} />}
          {view === 'recovery' && <Recovery data={data} client={client} actor={actor} action={action} demo={demo} />}
          {controlViews.has(view) && <ControlWorkspace view={view as ControlView} data={control} bridge={data} client={client} demo={demo} actor={actor} user={user} notify={notify} refresh={() => refreshControl()} />}
          {control.errors.length > 0 && controlViews.has(view) && <div className="control-errors"><CircleAlert size={15} />Some control-plane data could not be loaded. Check your assigned role and API logs.</div>}
        </div>
      </main>
      {toast && <div className={`toast ${toast.tone}`} role="status">{toast.tone === 'success' ? <CheckCircle2 size={18} /> : <CircleAlert size={18} />}<span>{toast.message}</span><button onClick={() => setToast(null)} aria-label="Dismiss notification"><X size={16} /></button></div>}
    </div>
  )
}

function ConnectionScreen(props: {
  baseUrl: string; setBaseUrl: (value: string) => void; apiKey: string; setApiKey: (value: string) => void
  connecting: boolean; connectError: string; connect: (event: React.FormEvent) => void; startDemo: () => void; startSSO: () => void
}) {
  return <main className="connection-screen">
    <section className="connection-story">
      <div className="brand large"><div className="brand-mark"><span /><span /><span /></div><div><strong>BRIDGE</strong><span>CONTROL</span></div></div>
      <div className="connection-copy"><p className="overline">LEGACY SYSTEMS / ONE CONTROL PLANE</p><h1>Keep every connection<br /><em>accountable.</em></h1><p>Configure durable event routes, govern UI automation, and recover failures without losing the operational facts.</p></div>
      <div className="connection-topology" aria-label="Two legacy platforms connected through the event bridge"><div><ServerCog /><span>Legacy source</span></div><span className="flow-line"><i /></span><div className="bridge-node"><Zap /><span>Event bridge</span></div><span className="flow-line"><i /></span><div><ServerCog /><span>Legacy target</span></div></div>
      <p className="connection-foot">JetStream delivery · PostgreSQL authority · OpenTelemetry visibility</p>
    </section>
    <section className="connection-form-wrap">
      <form onSubmit={props.connect} className="connection-form">
        <div className="form-heading"><LockKeyhole size={22} /><div><h2>Connect to your bridge</h2><p>Use enterprise SSO or a dedicated operator API key.</p></div></div>
        <button className="primary-button" type="button" onClick={() => void props.startSSO()} disabled={props.connecting}><LogIn size={17} />Continue with OIDC / OAuth2</button>
        <div className="or"><span>or use API-key compatibility</span></div>
        <label>Bridge API URL<input type="url" value={props.baseUrl} onChange={(e) => props.setBaseUrl(e.target.value)} required placeholder="https://bridge.example.com" /></label>
        <label>API key<div className="input-with-icon"><KeyRound size={16} /><input type="password" value={props.apiKey} onChange={(e) => props.setApiKey(e.target.value)} required autoComplete="off" placeholder="Held in memory for this session" /></div></label>
        {props.connectError && <div className="form-error" role="alert"><CircleAlert size={16} />{props.connectError}</div>}
        <button className="primary-button" type="submit" disabled={props.connecting}>{props.connecting ? <LoaderCircle className="spin" size={17} /> : <ArrowRight size={17} />}{props.connecting ? 'Checking connection…' : 'Connect securely'}</button>
        <p className="key-note"><ShieldCheck size={14} />The key is cleared after connection setup and is never written to local storage.</p>
        <div className="or"><span>or preview</span></div>
        <button className="secondary-button" type="button" onClick={props.startDemo}><Activity size={17} />Explore the operations demo</button>
      </form>
    </section>
  </main>
}

function Overview({ data, setView }: { data: BridgeData; setView: (view: View) => void }) {
  const open = data.platforms.filter((item) => isOpenCircuit(item.circuit?.state))
  const recent = data.workflows.slice().sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0]
  return <>
    <div className="page-heading"><div><p className="overline">OPERATIONS / REAL TIME</p><h1>System overview</h1><p>Authoritative event activity and legacy connection health.</p></div><button className="primary-button compact" onClick={() => setView('setup')}><Plus size={17} />New configuration</button></div>
    <section className="metric-strip" aria-label="Key operating metrics">
      <div><span>Unique events</span><strong>{data.counts.event_count.toLocaleString()}</strong><small>Exact ledger count</small></div>
      <div><span>Lifecycle transitions</span><strong>{data.counts.transition_count.toLocaleString()}</strong><small>All registered routes</small></div>
      <div><span>Active workflows</span><strong>{activeLabel(data.workflows.filter((item) => item.status === 'active').length)}</strong><small>Approved UI versions</small></div>
      <div className={open.length ? 'metric-warning' : ''}><span>Attention required</span><strong>{String(open.length + data.deadLetters.length).padStart(2, '0')}</strong><small>{open.length} circuits · {data.deadLetters.length} dead letters</small></div>
    </section>
    <div className="overview-grid">
      <section className="route-panel">
        <div className="section-heading"><div><p className="overline">EVENT TOPOLOGY</p><h2>Registered routes</h2></div><Badge tone="cyan">{data.routes.length} routes</Badge></div>
        <div className="route-list">{data.routes.map((route) => <div className="route-row" key={route.name}>
          <div className="route-node"><span>{route.source}</span><small>SOURCE</small></div>
          <div className="route-connection"><span /><div><ArrowRight size={17} /><small>{route.event_type}</small></div><span /></div>
          <div className="route-node target"><span>{route.target}</span><small>{route.operation}</small></div>
          <button className="row-action" onClick={() => { openRouteInDesigner(route.name); setView('designer') }} aria-label={`Inspect ${route.name}`}><ChevronRight size={18} /></button>
        </div>)}</div>
        {!data.routes.length && <EmptyState icon={Network} title="No routes configured" text="Use Setup to define your first platforms and event route." action="Open setup" onAction={() => setView('setup')} />}
      </section>
      <aside className="attention-panel">
        <div className="section-heading"><div><p className="overline">ACTION QUEUE</p><h2>Needs attention</h2></div><span className="attention-count">{open.length + data.deadLetters.length}</span></div>
        {open.map((platform) => <button className="attention-item" key={platform.name} onClick={() => setView('platforms')}><CircleAlert size={18} /><div><strong>{platform.name} circuit {platform.circuit?.state.replace('_', '-')}</strong><span>{platform.circuit?.last_error || 'Controlled recovery in progress'}</span></div><ChevronRight size={16} /></button>)}
        {data.deadLetters.slice(0, 3).map((item) => <button className="attention-item" key={`${item.route}-${item.event_id}`} onClick={() => setView('recovery')}><FileClock size={18} /><div><strong>Dead letter on {item.route}</strong><span>{item.event_id}</span></div><ChevronRight size={16} /></button>)}
        {!open.length && !data.deadLetters.length && <div className="all-clear"><CheckCircle2 size={28} /><strong>All routes clear</strong><p>No open circuits or unresolved dead letters.</p></div>}
      </aside>
    </div>
    <section className="operations-lower">
      <div className="section-heading"><div><p className="overline">PLATFORM REGISTRY</p><h2>Connection posture</h2></div><button className="text-button" onClick={() => setView('platforms')}>Manage platforms<ArrowRight size={15} /></button></div>
      <div className="platform-table-wrap"><table><thead><tr><th>Platform</th><th>Source</th><th>Target</th><th>Worker pool</th><th>Circuit</th><th>Concurrency</th></tr></thead><tbody>{data.platforms.map((platform) => <tr key={platform.name}><td><strong>{platform.name}</strong></td><td>{platform.source_connector || '—'}</td><td>{platform.target_connector || '—'}</td><td><code>{platform.worker_pool}</code></td><td><span className="circuit-label"><StatusDot state={platform.circuit?.state} />{platform.circuit?.state.replace('_', '-') || 'unknown'}</span></td><td>{platform.max_concurrency}</td></tr>)}</tbody></table></div>
      {recent && <div className="last-change"><GitBranch size={16} /><span>Latest workflow change</span><strong>{recent.platform}/{recent.name} v{recent.version}</strong><Badge tone={recent.status === 'active' ? 'green' : 'neutral'}>{statusLabels[recent.status]}</Badge><time>{formatTime(recent.updated_at)}</time></div>}
    </section>
  </>
}

function activeLabel(value: number) { return String(value).padStart(2, '0') }

function Platforms({ data, actor, action }: { data: BridgeData; actor: string; action: (path: string, body: unknown, success: string) => Promise<Record<string, unknown> | null> }) {
  const [selected, setSelected] = useState<Platform | null>(null)
  async function reset(platform: Platform) {
    if (!window.confirm(`Reset the ${platform.name} circuit? Use this only after the underlying platform is healthy.`)) return
    await action(`/api/v1/platforms/${platform.name}/circuit/reset`, { actor }, `${platform.name} circuit reset`)
  }
  return <>
    <div className="page-heading"><div><p className="overline">REGISTRY / AVAILABILITY</p><h1>Platforms & circuits</h1><p>Per-platform concurrency, connector assignments, and controlled recovery.</p></div><Badge tone="cyan">{data.platforms.length} registered</Badge></div>
    <div className="platform-layout">
      <section className="platform-list">{data.platforms.map((platform) => <button key={platform.name} className={`platform-item ${selected?.name === platform.name ? 'selected' : ''}`} onClick={() => setSelected(platform)}><div className="platform-item-heading"><StatusDot state={platform.circuit?.state} /><strong>{platform.name}</strong><Badge>{platform.worker_pool}</Badge></div><div className="connector-pair"><span>{platform.source_connector || 'no source'}</span><ArrowRight size={15} /><span>{platform.target_connector || 'no target'}</span></div><small>{platform.route_count} routes · max {platform.max_concurrency} concurrent</small></button>)}</section>
      <section className="platform-inspector">
        {selected ? <><div className="inspector-heading"><div><p className="overline">PLATFORM INSPECTOR</p><h2>{selected.name}</h2></div><Badge tone={selected.circuit?.state === 'closed' ? 'green' : 'amber'}>{selected.circuit?.state.replace('_', '-')}</Badge></div>
          <dl className="detail-grid"><div><dt>Source connector</dt><dd>{selected.source_connector || 'Not assigned'}</dd></div><div><dt>Target connector</dt><dd>{selected.target_connector || 'Not assigned'}</dd></div><div><dt>Failure threshold</dt><dd>{selected.circuit_breaker.failure_threshold}</dd></div><div><dt>Current failures</dt><dd>{selected.circuit?.failure_count ?? 0}</dd></div><div><dt>Generation</dt><dd>{selected.circuit?.generation ?? 0}</dd></div><div><dt>Recovery probe</dt><dd>{selected.circuit?.half_open_inflight ? 'In flight' : 'Not in flight'}</dd></div></dl>
          <div className="circuit-explainer"><ShieldCheck size={19} /><div><strong>Failure isolation is active</strong><p>Open circuits defer target calls without consuming normal delivery attempts. One half-open probe controls recovery.</p></div></div>
          {selected.circuit?.last_error && <div className="error-detail"><span>Last recorded error</span><code>{selected.circuit.last_error}</code></div>}
          <button className="secondary-button" onClick={() => void reset(selected)} disabled={selected.circuit?.state === 'closed'}><RotateCcw size={16} />Reset circuit</button>
        </> : <EmptyState icon={Network} title="Select a platform" text="Inspect connector health, failure counts, and recovery ownership." />}
      </section>
    </div>
    <section className="route-inventory"><div className="section-heading"><div><p className="overline">ROUTE OWNERSHIP</p><h2>Field contracts</h2></div></div>{data.routes.map((route) => <details key={route.name}><summary><span><strong>{route.name}</strong><small>{route.source} → {route.target}</small></span><Badge>{route.event_type}</Badge><ChevronRight size={16} /></summary><div className="route-detail"><span>Operation <code>{route.operation}</code></span><span>Allowed fields</span><div>{route.fields.map((field) => <code key={field}>{field}</code>)}</div></div></details>)}</section>
  </>
}

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  useEffect(() => {
    const handler = (event: KeyboardEvent) => { if (event.key === 'Escape') onClose() }
    document.addEventListener('keydown', handler)
    return () => document.removeEventListener('keydown', handler)
  }, [onClose])
  return <div className="modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}><section className="modal" role="dialog" aria-modal="true" aria-label={title}><div className="modal-heading"><h2>{title}</h2><button className="icon-button" onClick={onClose} aria-label="Close dialog"><X size={20} /></button></div>{children}</section></div>
}

function Workflows({ data, actor, action, demo, client, onChanged }: { data: BridgeData; actor: string; action: (path: string, body: unknown, success: string) => Promise<Record<string, unknown> | null>; demo: boolean; client: BridgeClient | null; onChanged: () => void }) {
  const [modal, setModal] = useState<'record' | 'import' | 'browser' | null>(null)
  // B10: keep the open window in step with the latest data (it used to keep the snapshot it was opened with)
  const [picked, setSelected] = useState<Workflow | null>(null)
  const selected = picked ? (data.workflows.find(item => item.workflow_id === picked.workflow_id) ?? picked) : null
  const [filter, setFilter] = useState('')
  const shown = data.workflows.filter((item) => `${item.platform} ${item.name} ${item.status}`.toLowerCase().includes(filter.toLowerCase()))
  async function transition(workflow: Workflow, status: 'approved' | 'canary' | 'active') {
    const result = await action(`/api/v1/workflows/${workflow.workflow_id}/${status === 'approved' ? 'approve' : status === 'active' ? 'activate' : status}`, { actor }, `${workflow.name} ${status}`)
    if (result && demo) setSelected(null)
  }
  return <>
    <div className="page-heading"><div><p className="overline">UI AUTOMATION / GOVERNANCE</p><h1>Workflow registry</h1><p>Immutable versions, replay evidence, human approval, and controlled rollout.</p></div><div className="heading-actions"><button className="secondary-button compact" onClick={() => setModal('import')}><Upload size={16} />Import Codegen</button><button className="secondary-button compact" onClick={() => setModal('record')}><Plus size={16} />New recording</button><button className="primary-button compact" onClick={() => setModal('browser')} disabled={demo || !client}><Play size={16} />Record in browser</button></div></div>
    <div className="governance-line"><span><Check size={14} />Record</span><i /><span><Check size={14} />Replay validate</span><i /><span><LockKeyhole size={14} />Human approval</span><i /><span><Activity size={14} />Canary</span><i /><span><Zap size={14} />Activate</span></div>
    <div className="toolbar"><label className="search-box"><Search size={16} /><input value={filter} onChange={(event) => setFilter(event.target.value)} placeholder="Filter platform, workflow, or status" /></label><Badge tone={data.capabilities.temporal.enabled ? 'cyan' : 'neutral'}><Clock3 size={12} />Temporal {data.capabilities.temporal.enabled ? 'enabled' : 'disabled'}</Badge></div>
    <section className="workflow-table"><table><thead><tr><th>Workflow</th><th>Version</th><th>Replay evidence</th><th>Status</th><th>Last changed</th><th><span className="sr-only">Actions</span></th></tr></thead><tbody>{shown.map((workflow) => <tr key={workflow.workflow_id}><td><button className="workflow-name" onClick={() => setSelected(workflow)}><strong>{workflow.platform}/{workflow.name}</strong><code>{workflow.workflow_id.slice(0, 8)}</code></button></td><td>v{workflow.version}</td><td><span className={workflow.successful_replays >= workflow.required_successful_replays ? 'evidence-good' : ''}>{workflow.successful_replays}/{workflow.required_successful_replays} successful</span>{workflow.replay_failures > 0 && <small className="failure-text">{workflow.replay_failures} failures</small>}</td><td><Badge tone={workflow.status === 'active' ? 'green' : workflow.status === 'canary' ? 'amber' : workflow.status === 'validated' ? 'cyan' : 'neutral'}>{statusLabels[workflow.status]}</Badge></td><td>{formatTime(workflow.updated_at)}</td><td><button className="row-action" onClick={() => setSelected(workflow)} aria-label={`Manage ${workflow.name}`}><ChevronRight size={17} /></button></td></tr>)}</tbody></table>{!shown.length && <EmptyState icon={GitBranch} title="No workflows found" text="Create a governed recording or import Playwright Codegen." action="New recording" onAction={() => setModal('record')} />}</section>
    <p className="page-note"><ShieldCheck size={15} />OpenRPA robots run OpenRPA-native workflows through durable jobs. This registry governs Playwright browser workflows; it does not convert OpenRPA recordings into Playwright code.</p>
    {modal === 'record' && <RecordingModal data={data} actor={actor} action={action} onClose={() => setModal(null)} />}
    {modal === 'browser' && client && <BrowserRecorder client={client} platforms={data.platforms.map(p => p.name)} onClose={() => setModal(null)} />}
    {modal === 'import' && <ImportModal data={data} actor={actor} action={action} onClose={() => setModal(null)} />}
    {selected && <Modal title={`${selected.platform}/${selected.name} · v${selected.version}`} onClose={() => setSelected(null)}>
      <div className="workflow-modal-status"><Badge tone={selected.status === 'active' ? 'green' : 'cyan'}>{statusLabels[selected.status]}</Badge><span>{selected.steps.length} actions · {selected.verify.length} verification steps</span></div>
      <dl className="detail-grid"><div><dt>Created by</dt><dd>{who(selected.created_by)}</dd></div><div><dt>Approved by</dt><dd>{who(selected.approved_by, 'Pending approval')}</dd></div><div><dt>Successful replays</dt><dd>{selected.successful_replays}/{selected.required_successful_replays}</dd></div><div><dt>Replay failures</dt><dd>{selected.replay_failures}</dd></div></dl>
      {client && !demo && <WorkflowReplay client={client} workflow={selected} onFinished={onChanged} />}
      {client && !demo && <WorkflowVideo client={client} workflowId={selected.workflow_id} />}
      <WorkflowSteps steps={selected.steps} verify={selected.verify} />
      {selected.last_replay_error && <div className="error-detail"><span>Last replay error</span><code>{selected.last_replay_error}</code></div>}
      {selected.status === 'draft' && <div className="evidence-actions"><p>Record evidence from an isolated replay. A failed replay resets consecutive successes and revokes approval.</p><div><button className="secondary-button" onClick={() => void action(`/api/v1/workflows/${selected.workflow_id}/replay-evidence`, { successful: false, detail: 'Operator-recorded failed replay' }, 'Failed replay recorded')}><CircleAlert size={15} />Record failure</button><button className="primary-button" onClick={() => void action(`/api/v1/workflows/${selected.workflow_id}/replay-evidence`, { successful: true, detail: 'Operator-confirmed isolated replay' }, 'Successful replay recorded')}><Check size={15} />Record success</button></div></div>}
      <div className="modal-actions">
        {selected.status === 'validated' && <><button className="primary-button" onClick={() => void transition(selected, 'approved')}><LockKeyhole size={16} />Approve as {actor}</button>{data.capabilities.temporal.enabled && <button className="secondary-button" onClick={() => void action('/api/v1/orchestrations/rollouts', { workflow_id: selected.workflow_id, actor, canary_wait_seconds: 900 }, 'Durable rollout started')}><Clock3 size={16} />Start durable rollout</button>}</>}
        {selected.status === 'approved' && <button className="primary-button" onClick={() => void transition(selected, 'canary')}><Activity size={16} />Promote to canary</button>}
        {(selected.status === 'approved' || selected.status === 'canary') && <button className="primary-button" onClick={() => void transition(selected, 'active')}><Zap size={16} />Activate version</button>}
        {selected.status === 'active' && <button className="danger-button" onClick={() => { if (window.confirm('Roll back to the newest validated previous version?')) void action(`/api/v1/workflows/rollback/${selected.platform}/${selected.name}`, { actor }, 'Previous workflow version activated') }}><RotateCcw size={16} />Roll back</button>}
      </div>
    </Modal>}
  </>
}

function RecordingModal({ data, actor, action, onClose }: { data: BridgeData; actor: string; action: (path: string, body: unknown, success: string) => Promise<Record<string, unknown> | null>; onClose: () => void }) {
  const [session, setSession] = useState<Record<string, unknown> | null>(null)
  const [platform, setPlatform] = useState(data.platforms[0]?.name || '')
  const [name, setName] = useState('upsert')
  const [steps, setSteps] = useState<Array<{ action: string; selector: string; value: string; verification: boolean }>>([{ action: 'click', selector: '', value: '', verification: false }])
  const [error, setError] = useState('')
  async function submit(event: React.FormEvent) {
    event.preventDefault()
    setError('')
    if (!session) {
      const result = await action('/api/v1/workflow-recordings', { platform, name, created_by: actor, required_successful_replays: 2 }, 'Recording session started')
      if (result) setSession(result)
      return
    }
    for (const step of steps) {
      const body: Record<string, unknown> = { action: step.action }
      if (step.selector) body.selector = step.selector
      if (step.value) body[step.action === 'goto' || step.action === 'wait_for_url' ? 'url' : 'value'] = step.value
      const result = await action(`/api/v1/workflow-recordings/${session.session_id}/steps`, { step: body, verification: step.verification }, 'Step added')
      if (!result) return
    }
    const result = await action(`/api/v1/workflow-recordings/${session.session_id}/complete`, {}, 'Immutable draft workflow created')
    if (result) onClose()
  }
  return <Modal title="Guided workflow recording" onClose={onClose}><form onSubmit={submit}>
    <p className="modal-intro">Capture supported browser steps server-side. For full UI capture, use Playwright Codegen and import it; never paste credentials into steps.</p>
    {!session ? <div className="form-grid"><label>Target platform<select value={platform} onChange={(event) => setPlatform(event.target.value)}>{data.platforms.map((item) => <option key={item.name}>{item.name}</option>)}</select></label><label>Workflow name<input value={name} onChange={(event) => setName(event.target.value)} pattern="[a-zA-Z0-9_-]+" required /></label></div> : <div className="recording-steps"><div className="session-id"><StatusDot /><span>Recording session</span><code>{String(session.session_id)}</code></div>{steps.map((step, index) => <div className="step-row" key={index}><select aria-label={`Step ${index + 1} action`} value={step.action} onChange={(event) => setSteps(steps.map((item, i) => i === index ? { ...item, action: event.target.value } : item))}>{['goto', 'click', 'fill', 'press', 'select_option', 'wait_for_selector', 'wait_for_url', 'assert_text'].map((value) => <option key={value}>{value}</option>)}</select><input aria-label={`Step ${index + 1} selector`} value={step.selector} onChange={(event) => setSteps(steps.map((item, i) => i === index ? { ...item, selector: event.target.value } : item))} placeholder="CSS selector (optional for semantic steps)" /><input aria-label={`Step ${index + 1} value`} value={step.value} onChange={(event) => setSteps(steps.map((item, i) => i === index ? { ...item, value: event.target.value } : item))} placeholder="Value or URL" /><label className="check-label"><input type="checkbox" checked={step.verification} onChange={(event) => setSteps(steps.map((item, i) => i === index ? { ...item, verification: event.target.checked } : item))} />Verify</label><button type="button" className="icon-button" onClick={() => setSteps(steps.filter((_, i) => i !== index))} disabled={steps.length === 1} aria-label={`Remove step ${index + 1}`}><X size={16} /></button></div>)}<button type="button" className="text-button" onClick={() => setSteps([...steps, { action: 'click', selector: '', value: '', verification: false }])}><Plus size={15} />Add step</button></div>}
    {error && <p className="form-error">{error}</p>}<div className="modal-actions"><button type="button" className="secondary-button" onClick={onClose}>Cancel</button><button className="primary-button" type="submit">{session ? <><Check size={16} />Complete draft</> : <><ArrowRight size={16} />Start session</>}</button></div>
  </form></Modal>
}

function ImportModal({ data, actor, action, onClose }: { data: BridgeData; actor: string; action: (path: string, body: unknown, success: string) => Promise<Record<string, unknown> | null>; onClose: () => void }) {
  const [source, setSource] = useState('await page.goto("https://legacy.example.test/records")\nawait page.get_by_label("Name").fill("{{ event.payload.name }}")\nawait page.get_by_role("button", name="Save").click()\nawait expect(page.get_by_text("Saved")).to_be_visible()')
  const [platform, setPlatform] = useState(data.platforms[0]?.name || '')
  const [name, setName] = useState('upsert')
  async function submit(event: React.FormEvent) {
    event.preventDefault()
    const result = await action('/api/v1/workflows/import/playwright', { platform, name, created_by: actor, source, required_successful_replays: 2 }, 'Playwright Codegen imported as a draft')
    if (result) onClose()
  }
  return <Modal title="Import Playwright Codegen" onClose={onClose}><form onSubmit={submit}><p className="modal-intro">A restricted parser converts supported statements into browser steps. Submitted Python is never executed during import.</p><div className="form-grid"><label>Target platform<select value={platform} onChange={(event) => setPlatform(event.target.value)}>{data.platforms.map((item) => <option key={item.name}>{item.name}</option>)}</select></label><label>Workflow name<input value={name} onChange={(event) => setName(event.target.value)} pattern="[a-zA-Z0-9_-]+" required /></label></div><label>Codegen source<textarea className="code-input" value={source} onChange={(event) => setSource(event.target.value)} required rows={12} spellCheck={false} /></label><div className="modal-actions"><button type="button" className="secondary-button" onClick={onClose}>Cancel</button><button className="primary-button" type="submit"><Code2 size={16} />Parse and create draft</button></div></form></Modal>
}

type SetupPlatform = { name: string; baseUrl: string; sourceMode: 'playwright' | 'outbox'; targetMode: 'playwright' | 'openrpa'; rowSelector: string }
type SetupRoute = { name: string; eventType: string; source: string; target: string; operation: string; fields: string }

function Setup({ data, client, demo, notify }: { data: BridgeData; client: BridgeClient | null; demo: boolean; notify: (message: string, tone?: Toast['tone']) => void }) {
  const [step, setStep] = useState(1)
  const [platforms, setPlatforms] = useState<SetupPlatform[]>([
    { name: 'custom_app', baseUrl: 'https://custom-app.example.com', sourceMode: 'outbox', targetMode: 'playwright', rowSelector: '[data-record-id]' },
    { name: 'salesforce', baseUrl: 'https://login.salesforce.com', sourceMode: 'playwright', targetMode: 'playwright', rowSelector: '[data-record-id]' },
  ])
  const [routes, setRoutes] = useState<SetupRoute[]>([
    { name: 'custom_to_salesforce', eventType: 'record.changed', source: 'custom_app', target: 'salesforce', operation: 'upsert', fields: 'name,status,email' },
    { name: 'salesforce_to_custom', eventType: 'record.changed', source: 'salesforce', target: 'custom_app', operation: 'upsert', fields: 'name,status,email' },
  ])
  const [preview, setPreview] = useState('')
  const [validating, setValidating] = useState(false)

  function buildConfig() {
    const sources: Record<string, unknown> = {}
    const targets: Record<string, unknown> = {}
    const registry: Record<string, unknown> = {}
    for (const platform of platforms) {
      const env = platform.name.toUpperCase()
      const authentication = {
        check_url: platform.baseUrl,
        authenticated_selector: '[data-authenticated="true"], nav',
        login_steps: [
          { action: 'goto', url: platform.baseUrl },
          { action: 'fill', label: 'Username', value: `{{ env.${env}_USERNAME }}` },
          { action: 'fill', label: 'Password', value: `{{ env.${env}_PASSWORD }}` },
          { action: 'click', role: 'button', name: 'Log in' },
        ],
      }
      if (platform.sourceMode === 'outbox') {
        sources[platform.name] = { mode: 'outbox', dsn_env: `${env}_DATABASE_URL`, table: 'integration_outbox', system: platform.name }
      } else {
        sources[platform.name] = { mode: 'playwright', browser: { headless: true, storage_state: `artifacts/${platform.name}-state.json`, authentication }, poll: { url: platform.baseUrl, row_selector: platform.rowSelector, record_id_attribute: 'data-record-id', fields: { name: '[data-field="name"]' }, event_type: 'record.changed', limit: 100 } }
      }
      targets[platform.name] = platform.targetMode === 'openrpa'
        ? { mode: 'openrpa', poll_interval_seconds: 1, job_timeout_seconds: 300, lease_seconds: 180 }
        : { mode: 'playwright', browser: { headless: true, storage_state: `artifacts/${platform.name}-state.json`, authentication }, before: [], operations: {} }
      registry[platform.name] = { enabled: true, worker_pool: 'default', max_concurrency: 2, circuit_breaker: { enabled: true, failure_threshold: 5, recovery_seconds: 30 } }
    }
    for (const route of routes) {
      const target = targets[route.target]
      if (route.target && target && typeof target === 'object' && 'operations' in target) {
        (target as { operations: Record<string, unknown> }).operations[route.operation] = { workflow_name: route.operation }
      }
    }
    return {
      bus: { mode: 'nats', url: 'nats://nats:4222', stream: 'LEGACY_BRIDGE', subject_prefix: 'legacy.bridge', replicas: 3 },
      store: { mode: 'postgres', dsn: '${BRIDGE_DATABASE_URL}' },
      processing: { max_attempts: 5, retry_base_seconds: 1, retry_max_seconds: 60 },
      api: { enabled: true, api_key_env: 'BRIDGE_API_KEY', docs_enabled: false, allow_workflow_replay: false },
      telemetry: { enabled: true, service_name: 'legacy-event-bridge', environment: 'production', otlp_endpoint: 'http://otel-collector:4318', sample_ratio: 0.1 },
      temporal: { enabled: false, address: 'temporal:7233', namespace: 'default', task_queue: 'legacy-bridge-governance' },
      platforms: registry, sources, targets,
      routes: routes.map((route) => ({ name: route.name, event_type: route.eventType, source: route.source, target: route.target, operation: route.operation, fields: route.fields.split(',').map((item) => item.trim()).filter(Boolean) })),
    }
  }

  async function validate() {
    setValidating(true)
    try {
      const config = buildConfig()
      if (demo) {
        setPreview(JSON.stringify(config, null, 2))
        setStep(3)
        notify('Demo configuration generated; connect a live API for server-side validation')
      } else if (client) {
        const result = await client.request<{ yaml: string }>('/api/v1/setup/preview', { method: 'POST', body: JSON.stringify({ config }) })
        setPreview(result.yaml)
        setStep(3)
        notify('Configuration validated by the bridge')
      }
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Validation failed', 'error')
    } finally { setValidating(false) }
  }

  function download() {
    const blob = new Blob([preview], { type: 'text/yaml' })
    const href = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = href
    anchor.download = 'bridge-production.yaml'
    anchor.click()
    URL.revokeObjectURL(href)
    notify('Configuration downloaded')
  }

  function updatePlatform(index: number, patch: Partial<SetupPlatform>) { setPlatforms(platforms.map((item, i) => i === index ? { ...item, ...patch } : item)) }
  function updateRoute(index: number, patch: Partial<SetupRoute>) { setRoutes(routes.map((item, i) => i === index ? { ...item, ...patch } : item)) }
  return <>
    <div className="page-heading"><div><p className="overline">GUIDED CONFIGURATION</p><h1>Set up the bridge</h1><p>Build and validate a deployment file. Applying it requires a controlled restart.</p></div><Badge><LockKeyhole size={12} />Environment-based secrets</Badge></div>
    <div className="setup-steps" aria-label="Setup progress">{['Register platforms', 'Define routes', 'Validate & export'].map((label, index) => <button key={label} className={step === index + 1 ? 'active' : step > index + 1 ? 'complete' : ''} onClick={() => { if (index + 1 < step) setStep(index + 1) }} disabled={index + 1 > step}><span>{step > index + 1 ? <Check size={15} /> : index + 1}</span>{label}</button>)}</div>
    <section className="setup-workspace">
      {step === 1 && <><div className="section-heading"><div><h2>Legacy platform registry</h2><p>Use lowercase names. Authentication steps use environment placeholders, never saved passwords.</p></div><button className="text-button" onClick={() => setPlatforms([...platforms, { name: `legacy_${platforms.length + 1}`, baseUrl: 'https://legacy.example.com', sourceMode: 'playwright', targetMode: 'playwright', rowSelector: '[data-record-id]' }])}><Plus size={15} />Add platform</button></div>
        <div className="setup-platforms">{platforms.map((platform, index) => <div className="setup-platform" key={index}><div className="setup-platform-number">{String(index + 1).padStart(2, '0')}</div><div className="form-grid"><label>Platform name<input value={platform.name} onChange={(event) => updatePlatform(index, { name: event.target.value })} pattern="[a-z][a-z0-9_]+" required /></label><label>Base URL<input type="url" value={platform.baseUrl} onChange={(event) => updatePlatform(index, { baseUrl: event.target.value })} required /></label><label>Source connector<select value={platform.sourceMode} onChange={(event) => updatePlatform(index, { sourceMode: event.target.value as SetupPlatform['sourceMode'] })}><option value="playwright">Playwright UI polling</option><option value="outbox">PostgreSQL transactional outbox</option></select></label><label>Target connector<select value={platform.targetMode} onChange={(event) => updatePlatform(index, { targetMode: event.target.value as SetupPlatform['targetMode'] })}><option value="playwright">Playwright workflow</option><option value="openrpa">OpenRPA durable job</option></select></label>{platform.sourceMode === 'playwright' && <label>Record row selector<input value={platform.rowSelector} onChange={(event) => updatePlatform(index, { rowSelector: event.target.value })} required /></label>}</div><button className="icon-button remove-platform" onClick={() => setPlatforms(platforms.filter((_, i) => i !== index))} disabled={platforms.length <= 2} aria-label={`Remove ${platform.name}`}><X size={17} /></button></div>)}</div>
        <div className="setup-note"><BookOpen size={18} /><p>The exported authentication sequence is a starting point. Adjust selectors to each legacy UI, keep MFA/CAPTCHA attended, and replace field mappings before production.</p></div>
        <div className="setup-actions"><span /><button className="primary-button" onClick={() => { setRoutes(routes.map((route) => platforms.some((p) => p.name === route.source) && platforms.some((p) => p.name === route.target) ? route : { ...route, source: platforms[0].name, target: platforms[1].name })); setStep(2) }}>Define event routes<ArrowRight size={16} /></button></div></>}
      {step === 2 && <><div className="section-heading"><div><h2>Bidirectional event contracts</h2><p>Each route owns its allowed payload fields and target operation.</p></div><button className="text-button" onClick={() => setRoutes([...routes, { name: `route_${routes.length + 1}`, eventType: 'record.changed', source: platforms[0].name, target: platforms[1].name, operation: 'upsert', fields: 'name,status' }])}><Plus size={15} />Add route</button></div>
        <div className="setup-routes">{routes.map((route, index) => <div className="setup-route" key={index}><div className="route-form-heading"><GitBranch size={17} /><strong>Route {index + 1}</strong><button className="icon-button" onClick={() => setRoutes(routes.filter((_, i) => i !== index))} disabled={routes.length === 1} aria-label={`Remove route ${index + 1}`}><X size={16} /></button></div><div className="form-grid"><label>Route name<input value={route.name} onChange={(event) => updateRoute(index, { name: event.target.value })} required /></label><label>Event type<input value={route.eventType} onChange={(event) => updateRoute(index, { eventType: event.target.value })} required /></label><label>Source<select value={route.source} onChange={(event) => updateRoute(index, { source: event.target.value })}>{platforms.map((item) => <option key={item.name}>{item.name}</option>)}</select></label><label>Target<select value={route.target} onChange={(event) => updateRoute(index, { target: event.target.value })}>{platforms.map((item) => <option key={item.name}>{item.name}</option>)}</select></label><label>Operation<input value={route.operation} onChange={(event) => updateRoute(index, { operation: event.target.value })} required /></label><label>Allowed fields<input value={route.fields} onChange={(event) => updateRoute(index, { fields: event.target.value })} placeholder="name,status,email" /></label></div></div>)}</div>
        <div className="setup-actions"><button className="secondary-button" onClick={() => setStep(1)}><ArrowDownLeft size={16} />Back</button><button className="primary-button" onClick={() => void validate()} disabled={validating}>{validating ? <LoaderCircle size={16} className="spin" /> : <ShieldCheck size={16} />}{validating ? 'Validating…' : 'Validate configuration'}</button></div></>}
      {step === 3 && <><div className="section-heading"><div><h2>Validated deployment file</h2><p>Review all UI selectors, environment names, and operations before applying.</p></div><Badge tone="green"><Check size={12} />{demo ? 'Demo generated' : 'Server validated'}</Badge></div><pre className="config-preview"><code>{preview}</code></pre><div className="setup-note"><ServerCog size={18} /><p>Download this file, set the referenced environment variables in your secrets manager, run <code>legacy-bridge validate --config …</code> and <code>migrate</code>, then restart the affected workloads.</p></div><div className="setup-actions"><button className="secondary-button" onClick={() => setStep(2)}><ArrowDownLeft size={16} />Back</button><button className="primary-button" onClick={download}><CloudDownload size={16} />Download YAML</button></div></>}
    </section>
    <div className="setup-reference"><span>Current runtime</span><strong>{data.platforms.length} platforms · {data.routes.length} routes</strong><small>Setup exports a new file; it does not mutate a running process.</small></div>
  </>
}

function Recovery({ data, client, actor, action, demo }: { data: BridgeData; client: BridgeClient | null; actor: string; action: (path: string, body: unknown, success: string) => Promise<Record<string, unknown> | null>; demo: boolean }) {
  const [eventId, setEventId] = useState('')
  const [eventResult, setEventResult] = useState<Record<string, unknown> | null>(null)
  const [searching, setSearching] = useState(false)
  const [route, setRoute] = useState('')
  const [limit, setLimit] = useState(25)
  const [rate, setRate] = useState(10)
  const [error, setError] = useState('')
  async function inspect(event: React.FormEvent) {
    event.preventDefault()
    setSearching(true)
    setError('')
    try {
      if (demo) {
        setEventResult({ event_id: eventId, state: 'dead_letter', routes: [{ route: 'invoice_to_finance', status: 'dead_letter' }], history: [{ transition: 'received' }, { transition: 'accepted' }, { transition: 'published' }, { transition: 'retry' }, { transition: 'dead_letter' }] })
      } else if (client) {
        setEventResult(await client.request<Record<string, unknown>>(`/api/v1/events/${encodeURIComponent(eventId)}`))
      }
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Event lookup failed'); setEventResult(null) } finally { setSearching(false) }
  }
  async function bulkReplay() {
    if (!window.confirm(`Replay up to ${limit} dead letters at ${rate}/second${route ? ` for ${route}` : ''}? The batch stops on the first publication error.`)) return
    await action('/api/v1/dead-letters/replay', { route: route || null, limit, rate_per_second: rate, actor }, 'Controlled replay completed')
  }
  const filtered = data.deadLetters.filter((item) => !route || item.route === route)
  return <>
    <div className="page-heading"><div><p className="overline">EVENT AUTHORITY / RECOVERY</p><h1>Recovery console</h1><p>Inspect exact lifecycle history and replay only after correcting the underlying cause.</p></div><Badge tone={data.deadLetters.length ? 'amber' : 'green'}>{data.deadLetters.length} unresolved</Badge></div>
    <div className="recovery-grid">
      <section className="event-inspector"><div className="section-heading"><div><p className="overline">EVENT LOOKUP</p><h2>Lifecycle history</h2></div><Search size={19} /></div><form onSubmit={inspect} className="event-search"><label><span className="sr-only">Event ID</span><input value={eventId} onChange={(e) => setEventId(e.target.value)} required placeholder="Enter an exact event ID" /></label><button className="primary-button compact" disabled={searching}>{searching ? <LoaderCircle className="spin" size={16} /> : <Search size={16} />}Inspect</button></form>{error && <div className="form-error"><CircleAlert size={16} />{error}</div>}{eventResult ? <div className="event-result"><div className="event-result-heading"><div><span>Event state</span><strong>{String(eventResult.state)}</strong></div><code>{String(eventResult.event_id)}</code></div><ol>{(eventResult.history as Array<Record<string, unknown>> || []).map((entry, index) => <li key={index}><span>{index + 1}</span><div><strong>{String(entry.transition)}</strong><small>{entry.route_name ? String(entry.route_name) : 'Lifecycle record'}{entry.attempt !== undefined ? ` · attempt ${String(entry.attempt)}` : ''}</small></div><CheckCircle2 size={16} /></li>)}</ol></div> : <EmptyState icon={Search} title="Trace one event" text="The authoritative ledger returns ordered transitions without exposing event payloads." />}</section>
      <section className="replay-controls"><div className="section-heading"><div><p className="overline">BULK REPLAY</p><h2>Bounded recovery</h2></div><RotateCcw size={19} /></div><label>Route<select value={route} onChange={(e) => setRoute(e.target.value)}><option value="">All routes</option>{data.routes.map((item) => <option key={item.name} value={item.name}>{item.name}</option>)}</select></label><div className="form-grid"><label>Maximum items<input type="number" min={1} max={500} value={limit} onChange={(e) => setLimit(Number(e.target.value))} /></label><label>Rate per second<input type="number" min={0.1} max={100} step={0.1} value={rate} onChange={(e) => setRate(Number(e.target.value))} /></label></div><div className="replay-warning"><CircleAlert size={17} /><p>Replay is at-least-once. Target idempotency still applies. The campaign stops on its first publication error.</p></div><button className="primary-button" onClick={() => void bulkReplay()} disabled={!filtered.length}><RotateCcw size={16} />Replay up to {Math.min(limit, filtered.length)} items</button></section>
    </div>
    <section className="dead-letter-list"><div className="section-heading"><div><p className="overline">UNRESOLVED WORK</p><h2>Dead-letter queue</h2></div><Badge>{filtered.length} shown</Badge></div><div className="dead-letter-table"><table><thead><tr><th>Route</th><th>Event ID</th><th>Recorded</th><th>Cause</th><th><span className="sr-only">Actions</span></th></tr></thead><tbody>{filtered.map((item) => <tr key={`${item.route}-${item.event_id}`}><td><strong>{item.route}</strong></td><td><code>{item.event_id}</code></td><td>{formatTime(item.created_at)}</td><td><span className="cause-text">{item.error || 'Inspect event history for details'}</span></td><td><button className="secondary-button compact" onClick={() => { if (window.confirm(`Replay ${item.event_id} on ${item.route}?`)) void action(`/api/v1/dead-letters/${item.route}/${item.event_id}/replay`, {}, 'Event republished') }}><RotateCcw size={14} />Replay</button></td></tr>)}</tbody></table>{!filtered.length && <EmptyState icon={CheckCircle2} title="No unresolved dead letters" text="This route filter is clear. Correct platform or mapping issues before replaying future failures." />}</div></section>
  </>
}

function EmptyState({ icon: Icon, title, text, action, onAction }: { icon: typeof Activity; title: string; text: string; action?: string; onAction?: () => void }) {
  return <div className="empty-state"><Icon size={26} /><strong>{title}</strong><p>{text}</p>{action && onAction && <button className="text-button" onClick={onAction}>{action}<ArrowRight size={14} /></button>}</div>
}

export default App

const ACTION_WORDS: Record<string, string> = {
  goto: 'Open', click: 'Click', fill: 'Type into', press: 'Press key in', select_option: 'Choose in',
  wait_for_selector: 'Wait for', wait_for_url: 'Wait until the address is', wait_for_timeout: 'Wait',
  assert_text: 'Check the page shows', screenshot: 'Take a screenshot',
  save_document: 'Save the PDF from',
}

/** Where a recorded step acts, in plain words ("button “Log in”", "field “Email”"). */
function stepTarget(step: Record<string, unknown>): string {
  const str = (key: string) => (typeof step[key] === 'string' && step[key] ? String(step[key]) : '')
  if (str('label')) return `field “${str('label')}”`
  if (str('role')) return `${str('role')}${str('name') ? ` “${str('name')}”` : ''}`
  if (str('placeholder')) return `field “${str('placeholder')}”`
  if (str('text')) return `“${str('text')}”`
  if (str('test_id')) return `test id ${str('test_id')}`
  if (str('selector')) return str('selector')
  return ''
}

/** "supplier_invoices?client_id=marina-desk-paper&document_type=invoice" -> "supplier_invoices · client marina-desk-paper · invoice" */
function documentTarget(value: string): string {
  const [source, query = ''] = value.split('?', 2)
  const params = new URLSearchParams(query)
  return [source, params.get('client_id') && `client ${params.get('client_id')}`, params.get('document_type'), params.get('profile_id') && `profile ${params.get('profile_id')}`]
    .filter(Boolean).join(' · ')
}

function WorkflowSteps({ steps, verify }: { steps: Record<string, unknown>[]; verify: Record<string, unknown>[] }) {
  const rows = [...steps.map(step => ({ step, check: false })), ...verify.map(step => ({ step, check: true }))]
  if (!rows.length) return null
  return <section className="wf-steps" aria-label="Workflow steps"><h3>Steps</h3><ol>
    {rows.map(({ step, check }, index) => {
      const action = String(step.action || '')
      const target = action === 'goto' || action === 'wait_for_url' ? String(step.url || '') : stepTarget(step)
      const value = step.value !== undefined && step.value !== null && step.value !== '' ? String(step.value) : ''
      const fallbacks = Array.isArray(step.selector_candidates) ? step.selector_candidates.length : 0
      return <li key={index} className={check ? 'wf-check' : ''}>
        <span className="wf-num">{index + 1}</span>
        <div><p>{check && <span className="wf-tag">Check</span>}<strong>{ACTION_WORDS[action] || action}</strong> {target && <span className="wf-target">{target}</span>}
          {action === 'wait_for_timeout' && step.timeout_ms ? ` ${Number(step.timeout_ms) / 1000} s` : ''}</p>
          {value && action === 'save_document' && <p className="wf-value">Sent to document intelligence: <code>{documentTarget(value)}</code></p>}
          {value && action !== 'save_document' && <p className="wf-value">{action === 'press' ? 'Key' : 'Value'}: <code>{value}</code></p>}
          {fallbacks > 0 && <p className="wf-meta">{fallbacks} backup locator{fallbacks > 1 ? 's' : ''} if the page changes</p>}</div>
      </li>
    })}
  </ol></section>
}

type ReplayRun = {
  run_id: string; status: 'running' | 'passed' | 'failed' | 'signed_out'; detail: string; step: number; steps_total: number
  current: string; session_used: boolean; video: boolean; evidence_recorded: boolean; actor: string; started_at: number
  documents: Array<{ file: string; bytes: number; from: string; source: string; status: string; job_id?: string; document_id?: string; detail?: string }>
}

const REPLAY_WORDS: Record<ReplayRun['status'], string> = {
  running: 'Running', passed: 'Passed', failed: 'Failed', signed_out: 'Sign-in expired',
}

/** Run the saved workflow as the robot would: a fresh browser that starts with the app's saved sign-in. */
function WorkflowReplay({ client, workflow, onFinished }: { client: BridgeClient; workflow: Workflow; onFinished: () => void }) {
  const [run, setRun] = useState<ReplayRun | null>(null)
  const [error, setError] = useState('')
  const [video, setVideo] = useState('')
  useEffect(() => {
    let cancelled = false
    client.request<{ items: ReplayRun[] }>(`/api/v1/replays?workflow_id=${workflow.workflow_id}`)
      .then(result => { if (!cancelled && result.items[0]) setRun(result.items[0]) }).catch(() => undefined)
    return () => { cancelled = true }
  }, [client, workflow.workflow_id])
  useEffect(() => {
    if (!run || run.status !== 'running') return
    const timer = window.setInterval(async () => {
      try {
        const next = await client.request<ReplayRun>(`/api/v1/replays/${run.run_id}`)
        setRun(next)
        if (next.status !== 'running') onFinished()
      } catch (exc) { setError(exc instanceof Error ? exc.message : String(exc)) }
    }, 1200)
    return () => window.clearInterval(timer)
  }, [client, run, onFinished])
  useEffect(() => {
    let url = ''
    setVideo('')
    if (run && run.status !== 'running' && run.video) {
      client.blob(`/api/v1/replays/${run.run_id}/video`).then(blob => { if (blob) { url = URL.createObjectURL(blob); setVideo(url) } }).catch(() => undefined)
    }
    return () => { if (url) URL.revokeObjectURL(url) }
  }, [client, run?.run_id, run?.status, run?.video])
  async function start() {
    setError('')
    try { setRun(await client.request<ReplayRun>('/api/v1/replays', { method: 'POST', body: JSON.stringify({ workflow_id: workflow.workflow_id }) })) }
    catch (exc) { setError(exc instanceof Error ? exc.message : String(exc)) }
  }
  const running = run?.status === 'running'
  const tone = run?.status === 'passed' ? 'good' : run?.status === 'running' ? 'busy' : 'bad'
  return <section className="wf-replay" aria-label="Run replay">
    <div className="wf-replay-head"><div><h3>Run replay</h3><p>The robot runs these steps in a fresh browser that starts with the sign-in saved for <strong>{workflow.platform}</strong>. No password is typed. The result counts as replay evidence.</p></div>
      <button className="primary-button" onClick={() => void start()} disabled={running}>{running ? <LoaderCircle size={15} className="spin" /> : <Play size={15} />}{running ? 'Running…' : 'Run replay'}</button></div>
    {error && <p className="wf-replay-error">{error}</p>}
    {run && <div className={`wf-replay-run ${tone}`}>
      <p className="wf-replay-status"><strong>{REPLAY_WORDS[run.status]}</strong>{running ? ` · step ${run.step} of ${run.steps_total}: ${run.current}` : ` · ${run.detail}`}</p>
      <p className="wf-replay-meta">{run.session_used ? <><KeyRound size={13} />Started signed in with the saved sign-in</> : <><CircleAlert size={13} />No saved sign-in for this app</>}{run.evidence_recorded && <> · <Check size={13} />Recorded as replay evidence</>} · {who(run.actor)} · {formatTime(new Date(run.started_at * 1000).toISOString())}</p>
      {run.documents.length > 0 && <ul className="wf-replay-docs">{run.documents.map((doc, index) => <li key={index}><FileCheck2 size={15} /><div><strong>{doc.file}</strong> <span>({Math.max(1, Math.round(doc.bytes / 1024))} KB from {doc.from})</span>
        <p>{doc.status === 'submitted' ? <>Sent to document intelligence ({doc.source}) · job <code>{String(doc.job_id).slice(0, 12)}</code>. Check it on Documents → Jobs.</> : doc.detail}</p></div></li>)}</ul>}
      {video && <video src={video} controls preload="metadata" playsInline />}
    </div>}
  </section>
}

/** The film of the recording session, kept with the workflow (one video per browser tab used). */
function WorkflowVideo({ client, workflowId }: { client: BridgeClient; workflowId: string }) {
  const [urls, setUrls] = useState<string[] | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let cancelled = false
    const made: string[] = []
    ;(async () => {
      try {
        const list = await client.request<{ videos: Array<{ part: number }> }>(`/api/v1/recorder/videos/${workflowId}`)
        for (const video of list.videos) {
          const blob = await client.blob(`/api/v1/recorder/videos/${workflowId}/${video.part}`)
          if (blob) made.push(URL.createObjectURL(blob))
        }
        if (!cancelled) setUrls([...made])
      } catch (exc) { if (!cancelled) setError(exc instanceof Error ? exc.message : String(exc)) }
    })()
    return () => { cancelled = true; made.forEach(url => URL.revokeObjectURL(url)) }
  }, [client, workflowId])
  if (error) return <p className="wf-video-note">Video could not be loaded ({error}).</p>
  if (urls === null) return <p className="wf-video-note">Loading the recording video…</p>
  if (!urls.length) return <p className="wf-video-note">No video for this workflow (only recordings made with “Record in browser” since 6 Dec are filmed).</p>
  return <section className="wf-video" aria-label="Recording video"><h3>Recording</h3>
    {urls.map((url, index) => <figure key={url}>{urls.length > 1 && <figcaption>{index === 0 ? 'Main tab' : `Tab ${index + 1}`}</figcaption>}
      <video src={url} controls preload="metadata" playsInline /></figure>)}</section>
}
