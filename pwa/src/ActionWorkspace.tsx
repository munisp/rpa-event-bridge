import { useEffect, useMemo, useState } from 'react'
import {
  ArrowDown, Bot, Calculator, Check, ChevronRight, CircleAlert, Clock3, Code2,
  FileSearch, GitBranch, Inbox, LoaderCircle, Mail, Play, Plus, RotateCcw,
  Route, Save, Send, ShieldCheck, Square, Trash2, Webhook, X, Zap,
} from 'lucide-react'
import type { AuthUser, BridgeClient, BridgeData, ControlData, ControlRecord } from '@/lib/bridge-api'
import { who } from './lib/people'

type Notify = (message: string, tone?: 'success' | 'error') => void
type Run = (path: string, body: unknown, success: string) => Promise<Record<string, any> | null>
interface Props {
  data: ControlData; bridge: BridgeData; client: BridgeClient | null; demo: boolean; actor: string
  user: AuthUser | null; notify: Notify; refresh: () => Promise<void>; run: Run
}
const pretty = (value: unknown) => JSON.stringify(value ?? {}, null, 2)
const time = (value?: string) => value ? new Intl.DateTimeFormat('en', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' }).format(new Date(value)) : '—'
const parse = (value: string) => {
  const result = JSON.parse(value)
  if (!result || Array.isArray(result) || typeof result !== 'object') throw new Error('Expected a JSON object')
  return result
}
const scalar = (value: string) => {
  if (!value) return null
  try { return JSON.parse(value) } catch { return value }
}
const blankStep = (index = 0): ControlRecord => ({
  step_id: `step-${index + 1}`, name: 'Send HTTPS request', kind: 'webhook', destination: 'https://actions.example.test/hook',
  secret_env: '', method: 'POST', headers: {}, payload: { event: '{{ event_type }}', record: '{{ source_record_id }}' },
  subject: '', body: '', target: '', operation: 'upsert', token_url: '', client_id_env: '', client_secret_env: '', scope: '',
  outputs: [], decision_path: 'decision', allowed_decisions: ['allow'], review_decisions: ['requires_review'],
  timeout_seconds: 30, max_attempts: 3, retry_backoff_seconds: 5, approval_required: false,
})
const activityDefaults = (kind: string): ControlRecord => {
  if (kind === 'document_analysis') return {
    name: 'Analyze PDF and extract canonical fields', destination: '', payload: {},
    outputs: [
      { source: 'fields.admission_date', target: 'payload.clinical.admission_date', data_type: 'date', required: true, minimum: null, maximum: null },
      { source: 'fields.discharge_date', target: 'payload.clinical.discharge_date', data_type: 'date', required: true, minimum: null, maximum: null },
    ],
  }
  if (kind === 'decision_service') return {
    name: 'Calculate days with external rules', destination: 'https://actions.example.test/healthcare/days',
    payload: { admission_date: '{{ payload.clinical.admission_date }}', discharge_date: '{{ payload.clinical.discharge_date }}' },
    outputs: [{ source: 'days', target: 'payload.authorized_days', data_type: 'integer', required: true, minimum: 0, maximum: 365 }],
    decision_path: 'decision', allowed_decisions: ['allow'], review_decisions: ['requires_review'],
  }
  return {}
}
const blankCondition = () => ({ path: 'payload.client_id', operator: 'eq', value: 'acme' })

function Empty({ title, detail }: { title: string; detail: string }) {
  return <div className="control-empty"><Zap size={24} /><strong>{title}</strong><p>{detail}</p></div>
}
function StepIcon({ kind }: { kind: string }) {
  if (kind === 'email') return <Mail size={17} />
  if (kind === 'document_analysis') return <FileSearch size={17} />
  if (kind === 'decision_service') return <Calculator size={17} />
  if (['route', 'robot'].includes(kind)) return kind === 'robot' ? <Bot size={17} /> : <Route size={17} />
  return <Webhook size={17} />
}

function OutputMappingEditor({ step, index, updateStep }: { step: ControlRecord; index: number; updateStep: (index: number, key: string, value: unknown) => void }) {
  if (!['document_analysis', 'decision_service'].includes(step.kind)) return null
  const outputs: ControlRecord[] = step.outputs || []
  const update = (position: number, key: string, value: unknown) => updateStep(index, 'outputs', outputs.map((output, at) => at === position ? { ...output, [key]: value } : output))
  return <div className="output-mapping-editor"><div className="document-section-title"><div><h3>Typed output allowlist</h3><p>{step.kind === 'document_analysis' ? 'Map validated canonical fields into durable payload paths. Review-required extraction stops the chain.' : 'Only these response fields enter durable context. Days should be an integer with explicit clinical limits.'}</p></div><button type="button" className="text-button" onClick={() => updateStep(index, 'outputs', [...outputs, { source: '', target: 'payload.', data_type: 'string', required: true, minimum: null, maximum: null }])}><Plus size={14} />Add output</button></div>{outputs.map((output, position) => <div className="output-mapping-row" key={position}><input aria-label={`Step ${index + 1} output ${position + 1} source`} required placeholder="days or fields.admission_date" value={output.source} onChange={event => update(position, 'source', event.target.value)} /><input aria-label={`Step ${index + 1} output ${position + 1} target`} required pattern="payload\..*" placeholder="payload.authorized_days" value={output.target} onChange={event => update(position, 'target', event.target.value)} /><select aria-label={`Step ${index + 1} output ${position + 1} type`} value={output.data_type || 'string'} onChange={event => update(position, 'data_type', event.target.value)}>{['string', 'number', 'integer', 'boolean', 'date', 'datetime', 'object', 'array'].map(value => <option key={value}>{value}</option>)}</select><input aria-label={`Step ${index + 1} output ${position + 1} minimum`} type="number" placeholder="Min" disabled={!['number', 'integer'].includes(output.data_type)} value={output.minimum ?? ''} onChange={event => update(position, 'minimum', event.target.value)} /><input aria-label={`Step ${index + 1} output ${position + 1} maximum`} type="number" placeholder="Max" disabled={!['number', 'integer'].includes(output.data_type)} value={output.maximum ?? ''} onChange={event => update(position, 'maximum', event.target.value)} /><label className="check-label"><input type="checkbox" checked={output.required !== false} onChange={event => update(position, 'required', event.target.checked)} />Required</label><button type="button" className="icon-button" aria-label={`Remove step ${index + 1} output ${position + 1}`} onClick={() => updateStep(index, 'outputs', outputs.filter((_, at) => at !== position))}><Trash2 size={15} /></button></div>)}{!outputs.length && <p className="activity-guidance">At least one output is required for document analysis. A decision gate may intentionally map no outputs.</p>}</div>
}

function DecisionPolicyEditor({ step, index, updateStep }: { step: ControlRecord; index: number; updateStep: (index: number, key: string, value: unknown) => void }) {
  if (step.kind !== 'decision_service') return null
  const list = (value: string) => value.split(',').map(item => item.trim()).filter(Boolean)
  return <div className="decision-policy-grid"><label>Decision response path<input required value={step.decision_path || 'decision'} onChange={event => updateStep(index, 'decision_path', event.target.value)} /></label><label>Allowed outcomes (comma-separated)<input required value={(step.allowed_decisions || ['allow']).join(', ')} onChange={event => updateStep(index, 'allowed_decisions', list(event.target.value))} /></label><label>Approval outcomes (comma-separated)<input value={(step.review_decisions || []).join(', ')} onChange={event => updateStep(index, 'review_decisions', list(event.target.value))} /><small>Review outcomes hold the chain for a separate approver; other outcomes stop permanently.</small></label></div>
}

export default function ActionWorkspace(props: Props) {
  const { data, run, demo } = props
  const [tab, setTab] = useState<'rules' | 'runs'>('runs')
  const runs = data.actionRuns || []
  const counts = {
    active: runs.filter(item => ['queued', 'running', 'retry_wait'].includes(item.status)).length,
    approval: runs.filter(item => item.status === 'awaiting_approval').length,
    completed: runs.filter(item => item.status === 'completed').length,
    attention: runs.filter(item => ['failed', 'dead_letter'].includes(item.status)).length,
  }
  return <>
    <div className="page-heading"><div><p className="overline">AUTOMATE / DURABLE BUSINESS ACTIONS</p><h1>Event Action Engine</h1><p>Turn bridge and document events into governed email, API, legacy-route, and robot work with idempotency, evidence, approval, and recovery.</p></div><div className="row-actions"><button className="secondary-button" disabled={demo} onClick={() => void run('/actions/dispatch', {}, 'Due action runs dispatched')}><Send size={16} />Dispatch due</button><button className="primary-button" onClick={() => setTab('rules')}><Plus size={16} />Design action rule</button></div></div>
    {demo && <div className="control-notice"><CircleAlert size={16} /><span>Demonstration data: inspect chains and validate rule definitions locally; live dispatch, approvals, replay, and cancellation require a connected API.</span></div>}
    <div className="action-metrics"><div><span>Active work</span><strong>{counts.active}</strong><small>Queued, running, or retrying</small></div><div className={counts.approval ? 'attention' : ''}><span>Approval gates</span><strong>{counts.approval}</strong><small>Sensitive actions held</small></div><div><span>Completed</span><strong>{counts.completed}</strong><small>All required steps succeeded</small></div><div className={counts.attention ? 'failed' : ''}><span>Recovery</span><strong>{counts.attention}</strong><small>Failed or dead-lettered</small></div></div>
    <div className="action-tabs" role="tablist" aria-label="Event action views"><button role="tab" aria-selected={tab === 'runs'} className={tab === 'runs' ? 'active' : ''} onClick={() => setTab('runs')}>Execution & evidence<span>{runs.length}</span></button><button role="tab" aria-selected={tab === 'rules'} className={tab === 'rules' ? 'active' : ''} onClick={() => setTab('rules')}>Governed rules<span>{data.actionRules.length}</span></button></div>
    {tab === 'rules' ? <RuleDesigner {...props} /> : <RunOperations {...props} />}
  </>
}

function RuleDesigner({ data, bridge, demo, actor, run, notify }: Props) {
  const activeRules = useMemo(() => data.actionRules.filter(item => item.status === 'active'), [data.actionRules])
  const [selectedId, setSelectedId] = useState(activeRules[0]?.rule_id || '')
  const selected = data.actionRules.find(item => item.rule_id === selectedId && item.status === 'active') || activeRules[0]
  const [editorOpen, setEditorOpen] = useState(false)
  const [editorKey, setEditorKey] = useState(0)
  const [form, setForm] = useState({ rule_id: 'document-automation', name: 'Document business automation', patterns: 'document.analyzed', allowlist: 'client_id\ndocument_id\nfields', mode: 'sequential', stop: true })
  const [conditions, setConditions] = useState<ControlRecord[]>([blankCondition()])
  const [steps, setSteps] = useState<ControlRecord[]>([blankStep()])
  const [payloadText, setPayloadText] = useState<Record<string, string>>({ 0: pretty(blankStep().payload) })
  const [headersText, setHeadersText] = useState<Record<string, string>>({ 0: '{}' })
  const [previewEvent, setPreviewEvent] = useState('document.analyzed')
  const [previewPayload, setPreviewPayload] = useState(pretty({ client_id: 'acme', document_id: 'invoice-1042', fields: { invoice_number: 'INV-1042', total: 1680 }, internal_note: 'not allowlisted' }))
  const [preview, setPreview] = useState<ControlRecord | null>(null)
  const [busy, setBusy] = useState('')

  function loadRule(rule?: ControlRecord) {
    if (!rule) {
      setForm({ rule_id: 'document-automation', name: 'Document business automation', patterns: 'document.analyzed', allowlist: 'client_id\ndocument_id\nfields', mode: 'sequential', stop: true })
      setConditions([blankCondition()]); setSteps([blankStep()]); setPayloadText({ 0: pretty(blankStep().payload) }); setHeadersText({ 0: '{}' })
    } else {
      setForm({ rule_id: rule.rule_id, name: rule.name, patterns: (rule.event_patterns || []).join('\n'), allowlist: (rule.payload_allowlist || []).join('\n'), mode: rule.execution_mode || 'sequential', stop: rule.stop_on_failure !== false })
      setConditions((rule.conditions || []).map((item: ControlRecord) => ({ ...item, value: typeof item.value === 'string' ? item.value : JSON.stringify(item.value) })))
      setSteps(rule.steps.map((step: ControlRecord) => ({ ...step })))
      setPayloadText(Object.fromEntries(rule.steps.map((step: ControlRecord, index: number) => [index, pretty(step.payload || {})])))
      setHeadersText(Object.fromEntries(rule.steps.map((step: ControlRecord, index: number) => [index, pretty(step.headers || {})])))
    }
    setEditorKey(value => value + 1); setEditorOpen(true)
  }
  function updateStep(index: number, key: string, value: unknown) { setSteps(items => items.map((item, position) => position === index ? { ...item, [key]: value } : item)) }
  function changeKind(index: number, kind: string) {
    const base = blankStep(index)
    const defaults = activityDefaults(kind)
    const nextPayload = defaults.payload ?? (kind === 'email' ? {} : steps[index]?.payload || base.payload)
    if (['document_analysis', 'decision_service'].includes(kind)) setForm(value => ({ ...value, mode: 'sequential' }))
    setSteps(items => items.map((item, position) => position === index ? {
      ...item, ...defaults, kind,
      destination: ['route', 'robot', 'document_analysis'].includes(kind) ? '' : defaults.destination || item.destination || base.destination,
      step_id: item.step_id,
      name: defaults.name || (kind === 'email' ? 'Send templated email' : ['route', 'robot'].includes(kind) ? 'Execute legacy target' : kind === 'oauth2_api' ? 'Call OAuth2 API' : item.name),
      payload: nextPayload,
      outputs: defaults.outputs || (['document_analysis', 'decision_service'].includes(kind) ? item.outputs || [] : []),
    } : item))
    setPayloadText(values => ({ ...values, [index]: pretty(nextPayload) }))
  }
  async function save(event: React.FormEvent) {
    event.preventDefault()
    if (steps.some(step => !/^[a-zA-Z0-9_-]+$/.test(step.step_id))) { notify('Step IDs may contain only letters, numbers, underscores, and hyphens', 'error'); return }
    if (new Set(steps.map(step => step.step_id)).size !== steps.length) { notify('Action step IDs must be unique', 'error'); return }
    if (form.mode === 'parallel' && steps.some(step => ['document_analysis', 'decision_service'].includes(step.kind))) { notify('Document and decision activities require sequential execution', 'error'); return }
    setBusy('save')
    try {
      const body = {
        rule_id: form.rule_id, name: form.name, event_patterns: form.patterns.split('\n').map(item => item.trim()).filter(Boolean),
        conditions: conditions.filter(item => item.path).map(item => ({ path: item.path, operator: item.operator, value: scalar(String(item.value ?? '')) })),
        payload_allowlist: form.allowlist.split('\n').map(item => item.trim()).filter(Boolean), execution_mode: form.mode,
        stop_on_failure: form.stop, created_by: actor,
        steps: steps.map((step, index) => ({
          ...step, headers: parse(headersText[index] || '{}'), payload: parse(payloadText[index] || '{}'),
          outputs: (step.outputs || []).map((output: ControlRecord) => ({
            ...output, required: output.required !== false,
            minimum: output.minimum === '' || output.minimum === null || output.minimum === undefined ? undefined : Number(output.minimum),
            maximum: output.maximum === '' || output.maximum === null || output.maximum === undefined ? undefined : Number(output.maximum),
          })),
          timeout_seconds: Number(step.timeout_seconds), max_attempts: Number(step.max_attempts), retry_backoff_seconds: Number(step.retry_backoff_seconds),
        })),
      }
      if (!body.event_patterns.length) throw new Error('At least one event pattern is required')
      if (demo) notify('Demo action rule validated; no production rule was saved')
      else { const result = await run('/actions/rules', body, 'Immutable action-rule draft created'); if (result) setEditorOpen(false) }
    } catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
    finally { setBusy('') }
  }
  async function previewMatches() {
    setBusy('preview')
    try {
      const payload = parse(previewPayload)
      if (demo) {
        const matches = activeRules.filter(rule => (rule.event_patterns || []).some((pattern: string) => pattern === previewEvent || pattern === '*' || (pattern.endsWith('*') && previewEvent.startsWith(pattern.slice(0, -1)))))
        setPreview({ matched: matches.length, rules: matches.map(rule => ({ rule, context: { event_type: previewEvent, payload: 'Restricted by each rule’s payload allowlist' } })) })
      } else if (!demo) {
        const result = await run('/actions/preview', { event_type: previewEvent, payload }, 'Dry-run matching completed; no action was executed')
        if (result) setPreview(result)
      }
    } catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
    finally { setBusy('') }
  }
  return <div className="action-rule-workspace">
    <div className="action-rule-layout"><aside className="action-rule-list"><div className="action-list-heading"><span>ACTIVE RULES</span><button className="icon-button" aria-label="Create action rule" onClick={() => loadRule()}><Plus size={17} /></button></div>{activeRules.map(rule => <button key={`${rule.rule_id}:${rule.version}`} className={selected?.rule_id === rule.rule_id ? 'selected' : ''} onClick={() => setSelectedId(rule.rule_id)}><Zap size={16} /><span><strong>{rule.name}</strong><small>{rule.event_patterns.join(' · ')}</small><small>{rule.steps.length} steps · v{rule.version}</small></span><ChevronRight size={15} /></button>)}{!activeRules.length && <Empty title="No active rules" detail="Create a draft and obtain separate approval before matching events." />}</aside><section className="control-panel action-rule-detail">{selected ? <><div className="section-heading"><div><p className="overline">{selected.rule_id} / VERSION {selected.version}</p><h2>{selected.name}</h2><p>{selected.execution_mode} execution · {selected.stop_on_failure ? 'stop downstream steps on failure' : 'continue independent steps after failure'}</p></div><div className="row-actions"><span className="control-pill active">{selected.status}</span><button className="secondary-button compact" onClick={() => loadRule(selected)}><GitBranch size={15} />New draft version</button></div></div><div className="rule-trigger"><span>WHEN</span><div><strong>{selected.event_patterns.join('  OR  ')}</strong><p>{selected.conditions.length ? selected.conditions.map((item: ControlRecord) => `${item.path} ${item.operator} ${JSON.stringify(item.value)}`).join('  AND  ') : 'No additional conditions'}</p></div></div><div className="rule-chain">{selected.steps.map((step: ControlRecord, index: number) => <div className="rule-chain-step" key={step.step_id}><span className="chain-index">{String(index + 1).padStart(2, '0')}</span><StepIcon kind={step.kind} /><div><strong>{step.name}</strong><code>{step.kind} · {step.kind === 'email' ? step.destination : step.target || step.destination || step.secret_env || 'governed activity'}{step.outputs?.length ? ` · ${step.outputs.length} output${step.outputs.length === 1 ? '' : 's'}` : ''}</code><small>Up to {step.max_attempts} attempts · {step.timeout_seconds}s timeout{step.approval_required ? ' · approval required' : ''}</small></div>{step.approval_required && <span className="control-pill awaiting_approval"><ShieldCheck size={12} />approval</span>}{index < selected.steps.length - 1 && <ArrowDown className="chain-arrow" size={17} />}</div>)}</div><div className="rule-governance"><ShieldCheck size={17} /><div><strong>Governed data boundary</strong><p>Only these payload paths can enter durable action context: <code>{selected.payload_allowlist.join(', ') || 'event metadata only'}</code></p><span>Created by {who(selected.created_by)} · activated by {who(selected.approved_by)}</span></div></div></> : <Empty title="Select an active rule" detail="Inspect its trigger, action chain, data boundary, and activation evidence." />}</section></div>
    {data.actionRules.some(item => item.status === 'draft') && <section className="control-panel action-draft-strip"><div className="section-heading"><div><h2>Draft activation queue</h2><p>Evaluation and authoring never activate a rule. Approver must differ from creator.</p></div></div>{data.actionRules.filter(item => item.status === 'draft').map(rule => <div className="release-gate-row" key={`${rule.rule_id}:${rule.version}`}><div><code>{rule.rule_id} · v{rule.version}</code><span>{rule.name} · {rule.steps.length} steps</span></div><span>Creator {who(rule.created_by)}</span><div className="row-actions"><button className="secondary-button compact" onClick={() => loadRule(rule)}>Copy into editor</button><button className="primary-button compact" disabled={demo} onClick={() => void run(`/actions/rules/${rule.rule_id}/activate`, { version: rule.version, actor }, `Action rule ${rule.rule_id} v${rule.version} activated`)}><Check size={15} />Activate</button></div></div>)}</section>}
    {editorOpen && <form key={editorKey} className="control-panel action-editor" onSubmit={event => void save(event)}><div className="section-heading"><div><p className="overline">VISUAL RULE DESIGNER</p><h2>Compose trigger → conditions → durable actions</h2><p>Secrets are environment references. Remote actions require HTTPS and an exact outbound-host allowlist.</p></div><button type="button" className="icon-button" aria-label="Close rule editor" onClick={() => setEditorOpen(false)}><X size={18} /></button></div><div className="action-editor-meta"><label>Rule ID<input required pattern="[a-zA-Z0-9_\-]+" value={form.rule_id} onChange={event => setForm({ ...form, rule_id: event.target.value })} /></label><label>Name<input required value={form.name} onChange={event => setForm({ ...form, name: event.target.value })} /></label><label>Event patterns<textarea required rows={2} value={form.patterns} onChange={event => setForm({ ...form, patterns: event.target.value })} /></label><label>Allowlisted payload paths<textarea rows={3} value={form.allowlist} onChange={event => setForm({ ...form, allowlist: event.target.value })} /><small>One path per line; blank means event metadata only.</small></label><div className="form-grid"><label>Execution<select value={form.mode} onChange={event => setForm({ ...form, mode: event.target.value })}><option value="sequential">Sequential chain</option><option value="parallel" disabled={steps.some(step => ['document_analysis', 'decision_service'].includes(step.kind))}>Parallel steps</option></select></label><label className="check-label action-stop"><input type="checkbox" checked={form.stop} onChange={event => setForm({ ...form, stop: event.target.checked })} />Stop sequential chain on failure</label></div></div><div className="condition-builder"><div className="document-section-title"><div><h3>Conditions</h3><p>Conditions inspect the in-memory event; only allowlisted values are persisted for execution.</p></div><button type="button" className="text-button" onClick={() => setConditions(items => [...items, blankCondition()])}><Plus size={14} />Add condition</button></div>{conditions.map((condition, index) => <div className="condition-row" key={index}><input aria-label={`Condition ${index + 1} path`} value={condition.path} onChange={event => setConditions(items => items.map((item, position) => position === index ? { ...item, path: event.target.value } : item))} /><select aria-label={`Condition ${index + 1} operator`} value={condition.operator} onChange={event => setConditions(items => items.map((item, position) => position === index ? { ...item, operator: event.target.value } : item))}>{['eq', 'ne', 'in', 'contains', 'exists', 'gt', 'gte', 'lt', 'lte', 'matches'].map(value => <option key={value}>{value}</option>)}</select><input aria-label={`Condition ${index + 1} value`} value={condition.value} onChange={event => setConditions(items => items.map((item, position) => position === index ? { ...item, value: event.target.value } : item))} placeholder='JSON or text, e.g. "acme"' /><button type="button" className="icon-button" aria-label={`Remove condition ${index + 1}`} onClick={() => setConditions(items => items.filter((_, position) => position !== index))}><Trash2 size={15} /></button></div>)}</div><div className="action-step-editor-list">{steps.map((step, index) => <article className="action-step-editor" key={index}><div className="action-step-editor-head"><span>{String(index + 1).padStart(2, '0')}</span><StepIcon kind={step.kind} /><strong>{step.name}</strong><button type="button" className="icon-button" disabled={steps.length === 1} aria-label={`Remove step ${index + 1}`} onClick={() => setSteps(items => items.filter((_, position) => position !== index))}><Trash2 size={15} /></button></div><div className="action-step-common"><label>Step ID<input required value={step.step_id} onChange={event => updateStep(index, 'step_id', event.target.value)} /></label><label>Name<input required value={step.name} onChange={event => updateStep(index, 'name', event.target.value)} /></label><label>Action type<select value={step.kind} onChange={event => changeKind(index, event.target.value)}>{['webhook', 'oauth2_api', 'email', 'route', 'robot', 'slack', 'teams', 'document_analysis', 'decision_service'].map(value => <option key={value}>{value}</option>)}</select></label></div>{step.kind === 'document_analysis' ? <p className="activity-guidance">Uses the event’s document reference/path and resolves its active client + document-type training policy. No business event is published by this inline activity.</p> : ['route', 'robot'].includes(step.kind) ? <div className="form-grid"><label>Registered target<select required value={step.target} onChange={event => updateStep(index, 'target', event.target.value)}><option value="">Choose target</option>{bridge.platforms.map(item => <option value={item.name} key={item.name}>{item.name} · {item.target_connector}</option>)}</select></label><label>Operation<input required value={step.operation} onChange={event => updateStep(index, 'operation', event.target.value)} /></label></div> : <div className="form-grid"><label>{step.kind === 'email' ? 'Recipients' : 'Destination URL'}<input type={step.kind === 'email' ? 'text' : 'url'} required={!step.secret_env} value={step.destination} onChange={event => updateStep(index, 'destination', event.target.value)} placeholder={step.kind === 'email' ? 'finance@example.com' : 'https://actions.example.test/hook'} /></label><label>Destination secret environment reference<input value={step.secret_env} onChange={event => updateStep(index, 'secret_env', event.target.value)} placeholder="ACTION_DESTINATION_URL" /></label></div>}{['oauth2_api', 'decision_service'].includes(step.kind) && <div className="oauth-fields"><label>Token URL<input type="url" required={step.kind === 'oauth2_api'} value={step.token_url} onChange={event => updateStep(index, 'token_url', event.target.value)} placeholder="https://auth.example.test/oauth/token" /></label><label>Client ID env<input required={step.kind === 'oauth2_api' || !!step.token_url} value={step.client_id_env} onChange={event => updateStep(index, 'client_id_env', event.target.value)} /></label><label>Client secret env<input required={step.kind === 'oauth2_api' || !!step.token_url} value={step.client_secret_env} onChange={event => updateStep(index, 'client_secret_env', event.target.value)} /></label><label>Scope<input value={step.scope} onChange={event => updateStep(index, 'scope', event.target.value)} /></label></div>}{step.kind === 'email' ? <><label>Subject template<input value={step.subject} onChange={event => updateStep(index, 'subject', event.target.value)} placeholder="Invoice {{ payload.fields.invoice_number }} approved" /></label><label>Body template<textarea rows={4} value={step.body} onChange={event => updateStep(index, 'body', event.target.value)} placeholder="Approved amount: {{ payload.fields.total }}" /></label></> : !['route', 'robot', 'document_analysis'].includes(step.kind) && <div className="form-grid"><label className="json-input">Mapped JSON payload<textarea className="mono" rows={5} value={payloadText[index] || '{}'} onChange={event => setPayloadText(values => ({ ...values, [index]: event.target.value }))} spellCheck={false} /></label><label className="json-input">Headers<textarea className="mono" rows={5} value={headersText[index] || '{}'} onChange={event => setHeadersText(values => ({ ...values, [index]: event.target.value }))} spellCheck={false} /><small>Use “env:SECRET_NAME” to resolve a header secret at execution time.</small></label></div>}<DecisionPolicyEditor step={step} index={index} updateStep={updateStep} /><OutputMappingEditor step={step} index={index} updateStep={updateStep} /><div className="action-retry-grid"><label>Timeout (seconds)<input type="number" min={1} max={3600} value={step.timeout_seconds} onChange={event => updateStep(index, 'timeout_seconds', event.target.value)} /></label><label>Maximum attempts<input type="number" min={1} max={20} value={step.max_attempts} onChange={event => updateStep(index, 'max_attempts', event.target.value)} /></label><label>Base backoff (seconds)<input type="number" min={0.001} max={3600} step="0.001" value={step.retry_backoff_seconds} onChange={event => updateStep(index, 'retry_backoff_seconds', event.target.value)} /></label><label className="check-label"><input type="checkbox" checked={!!step.approval_required} onChange={event => updateStep(index, 'approval_required', event.target.checked)} /><ShieldCheck size={14} />Require separate approval</label></div></article>)}</div><div className="action-editor-footer"><button type="button" className="secondary-button" onClick={() => setSteps(items => [...items, blankStep(items.length)])}><Plus size={16} />Add action step</button><button className="primary-button" disabled={busy !== ''}>{busy === 'save' ? <LoaderCircle size={16} className="spin" /> : <Save size={16} />}Save governed draft</button></div></form>}
    <section className="control-panel action-preview"><div className="section-heading"><div><p className="overline">DRY RUN · ZERO SIDE EFFECTS</p><h2>Preview event matching and payload boundaries</h2><p>Evaluate active rules without sending email, calling APIs, or dispatching RPA work.</p></div><Code2 size={22} /></div><div className="action-preview-grid"><div><label>Event type<input value={previewEvent} onChange={event => setPreviewEvent(event.target.value)} /></label><label className="json-input">Event payload<textarea className="mono" rows={9} value={previewPayload} onChange={event => setPreviewPayload(event.target.value)} spellCheck={false} /></label><button className="secondary-button" disabled={busy !== ''} onClick={() => void previewMatches()}>{busy === 'preview' ? <LoaderCircle size={16} className="spin" /> : <Play size={16} />}Preview active matches</button></div><div className="action-preview-result">{preview ? <><div className="preview-match-count"><strong>{preview.matched}</strong><span>matching active rules</span></div>{(preview.rules || []).map((item: ControlRecord) => <article key={`${item.rule.rule_id}:${item.rule.version}`}><strong>{item.rule.name} · v{item.rule.version}</strong><pre>{pretty(item.context)}</pre></article>)}{!preview.matched && <p>No active rule matched. No durable run was created.</p>}</> : <Empty title="No preview yet" detail="Submit an event to inspect matches and each rule’s restricted execution context." />}</div></div></section>
  </div>
}

function RunOperations({ data, demo, actor, run }: Props) {
  const [filter, setFilter] = useState('all')
  const [selected, setSelected] = useState(data.actionRuns[0]?.run_id || '')
  const [busy, setBusy] = useState('')
  const shown = filter === 'all' ? data.actionRuns : data.actionRuns.filter(item => item.status === filter)
  const current = data.actionRuns.find(item => item.run_id === selected) || shown[0]
  useEffect(() => { if (current && current.run_id !== selected) setSelected(current.run_id) }, [current, selected])
  async function execute(path: string, message: string) {
    setBusy(path)
    try { await run(path, { actor }, message) } finally { setBusy('') }
  }
  return <>{!data.actionRuns.length ? <Empty title="No durable action runs" detail="Activate a rule and publish a matching bridge or document event. Operational notifications remain separate." /> : <div className="action-run-layout"><section className="action-run-list"><div className="control-toolbar"><label>Status<select value={filter} onChange={event => setFilter(event.target.value)}><option value="all">All runs</option>{['queued', 'running', 'awaiting_approval', 'retry_wait', 'completed', 'dead_letter', 'failed', 'cancelled'].map(value => <option key={value}>{value}</option>)}</select></label><span>{shown.length} runs</span></div>{shown.map(item => <button className={`action-run-row ${current?.run_id === item.run_id ? 'selected' : ''}`} key={item.run_id} onClick={() => setSelected(item.run_id)}><span className={`action-run-state ${item.status}`} /><div><strong>{item.rule_id}</strong><code>{item.event_type}</code><small>{item.client_id || 'No client'} · {time(item.created_at)}</small></div><span className={`control-pill ${item.status}`}>{item.status.replaceAll('_', ' ')}</span><ChevronRight size={15} /></button>)}</section>{current && <section className="control-panel action-run-detail"><div className="section-heading"><div><p className="overline">RUN / {current.run_id}</p><h2>{current.event_type}</h2><p>{current.rule_id} v{current.rule_version} · event {current.event_id}</p></div><span className={`control-pill ${current.status}`}>{current.status.replaceAll('_', ' ')}</span></div><div className="action-run-facts"><div><span>Idempotency key</span><code>{current.idempotency_key}</code></div><div><span>Created</span><strong>{time(current.created_at)}</strong></div><div><span>Completed</span><strong>{time(current.completed_at)}</strong></div></div><div className="action-recovery-actions"><div><ShieldCheck size={16} /><span>Durable at-least-once execution · stable step idempotency keys · redacted response evidence</span></div><div className="row-actions">{current.status === 'awaiting_approval' && <button className="primary-button compact" disabled={demo || busy !== ''} onClick={() => void execute(`/actions/runs/${current.run_id}/approve`, 'Sensitive action step approved')}><Check size={15} />Approve held step</button>}{['dead_letter', 'failed', 'cancelled'].includes(current.status) && <button className="primary-button compact" disabled={demo || busy !== ''} onClick={() => void execute(`/actions/runs/${current.run_id}/replay`, 'Operator-controlled replay created with a new idempotency scope')}><RotateCcw size={15} />Replay as new run</button>}{['queued', 'retry_wait', 'awaiting_approval'].includes(current.status) && <button className="danger-button compact" disabled={demo || busy !== ''} onClick={() => void execute(`/actions/runs/${current.run_id}/cancel`, 'Pending action work cancelled')}><Square size={14} />Cancel</button>}</div></div><div className="execution-chain">{current.steps.map((step: ControlRecord, index: number) => <article className={`execution-step ${step.status}`} key={step.step_id}><div className="execution-step-head"><span className="chain-index">{String(index + 1).padStart(2, '0')}</span><StepIcon kind={step.kind} /><div><strong>{step.name}</strong><small>{step.kind} · {step.attempts} attempts{step.approved_by ? ` · approved by ${who(step.approved_by)}` : ''}</small></div><span className={`control-pill ${step.status}`}>{step.status.replaceAll('_', ' ')}</span></div>{step.next_attempt_at && <p className="retry-time"><Clock3 size={14} />Next eligible attempt {time(step.next_attempt_at)}</p>}{step.detail && <p className="execution-detail">{step.detail}</p>}{step.evidence?.length > 0 && <div className="attempt-timeline">{step.evidence.map((attempt: ControlRecord) => <div className={`attempt-record ${attempt.outcome}`} key={`${step.step_id}:${attempt.attempt}`}><span className="attempt-marker" /><div><strong>Attempt {attempt.attempt} · {attempt.outcome}</strong><small>{time(attempt.started_at)} → {time(attempt.finished_at)}</small><code>Idempotency {attempt.idempotency_key}</code>{attempt.response_status && <span>HTTP {attempt.response_status}</span>}{attempt.detail && <p>{attempt.detail}</p>}{attempt.response_excerpt && <pre>{attempt.response_excerpt}</pre>}</div></div>)}</div>}</article>)}</div><details className="action-context"><summary>Allowlisted execution context</summary><pre>{pretty(current.event_context)}</pre></details></section>}</div>}<div className="action-engine-note"><Inbox size={17} /><div><strong>Business actions are not operational notifications</strong><p>Notification rules handle deduplicated failure alerts. Action runs own durable business side effects, mapped payloads, step-level retries, approvals, response evidence, and explicit replay.</p></div></div></>
}
