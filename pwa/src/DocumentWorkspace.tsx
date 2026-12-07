import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Check, ChevronRight, CircleAlert, Download, Eye, FileCheck2, FileText,
  Inbox, LoaderCircle, Plus, RefreshCw, Save, ShieldCheck, Upload, X,
} from 'lucide-react'
import type { BridgeClient, ControlData, ControlRecord } from '@/lib/bridge-api'
import TrainingStudio from './TrainingStudio'
import { who } from './lib/people'

type Notify = (message: string, tone?: 'success' | 'error') => void
type Run = (path: string, body: unknown, success: string) => Promise<Record<string, any> | null>
type Tab = 'jobs' | 'review' | 'training' | 'schemas' | 'profiles'

interface Props {
  data: ControlData; client: BridgeClient | null; demo: boolean; actor: string
  notify: Notify; refresh: () => Promise<void>; run: Run
}

const asList = (value: unknown): ControlRecord[] => Array.isArray(value) ? value : []
const asText = (value: unknown, fallback = '—') => value === undefined || value === null || value === '' ? fallback : String(value)
const display = (value: unknown) => value === undefined || value === null ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value)
const formatTime = (value?: string) => value ? new Intl.DateTimeFormat('en', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }).format(new Date(value)) : '—'
const percent = (value: unknown) => `${(Number(value || 0) * 100).toFixed(0)}%`

function Status({ children }: { children: React.ReactNode }) {
  const tone = String(children)
  return <span className={`control-pill ${tone}`}>{children}</span>
}

function Empty({ title, detail }: { title: string; detail: string }) {
  return <div className="control-empty"><Inbox size={22} /><strong>{title}</strong><p>{detail}</p></div>
}

function PageHeading({ onIntake, onRefresh, refreshing }: { onIntake: () => void; onRefresh: () => void; refreshing: boolean }) {
  return <div className="page-heading"><div><p className="overline">INTELLIGENCE / DOCUMENT OPERATIONS</p><h1>Document intelligence</h1><p>Process PDF and Word documents outside RPA workers, govern client terminology, and release only validated canonical events.</p></div><div className="row-actions"><button className="secondary-button" onClick={onRefresh} disabled={refreshing}><RefreshCw size={16} className={refreshing ? 'spin' : ''} />Refresh</button><button className="primary-button" onClick={onIntake}><Upload size={16} />Submit document</button></div></div>
}

export default function DocumentWorkspace(props: Props) {
  const { data, demo, notify, refresh } = props
  const [tab, setTab] = useState<Tab>('review')
  const [selectedReview, setSelectedReview] = useState(data.documents[0]?.review_id || '')
  const [selectedJob, setSelectedJob] = useState(data.documentJobs[0]?.job_id || '')
  const [intakeOpen, setIntakeOpen] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const jobs = asList(data.documentJobs)
  const reviews = asList(data.documents)
  const schemas = asList(data.documentSchemas)
  const profiles = asList(data.documentProfiles)

  useEffect(() => {
    if (!reviews.some(item => item.review_id === selectedReview)) setSelectedReview(reviews[0]?.review_id || '')
  }, [reviews, selectedReview])
  useEffect(() => {
    if (!jobs.some(item => item.job_id === selectedJob)) setSelectedJob(jobs[0]?.job_id || '')
  }, [jobs, selectedJob])

  const counts = useMemo(() => ({
    active: jobs.filter(item => ['queued', 'processing'].includes(item.status)).length,
    review: jobs.filter(item => item.status === 'review_required').length,
    completed: jobs.filter(item => item.status === 'completed').length,
    failed: jobs.filter(item => ['failed', 'dead_letter', 'rejected'].includes(item.status)).length,
  }), [jobs])

  async function update() {
    if (demo) { notify('Demo data is already current'); return }
    setRefreshing(true)
    try { await refresh() } finally { setRefreshing(false) }
  }
  function openReview(reviewId: string) {
    setSelectedReview(reviewId)
    setTab('review')
  }

  const tabs: Array<{ id: Tab; label: string; count: number }> = [
    { id: 'jobs', label: 'Jobs', count: jobs.length },
    { id: 'review', label: 'Review', count: reviews.filter(item => ['pending', 'corrected'].includes(item.status)).length },
    { id: 'training', label: 'Training Studio', count: data.trainingSamples.length },
    { id: 'schemas', label: 'Canonical schemas', count: schemas.length },
    { id: 'profiles', label: 'Client profiles', count: profiles.length },
  ]

  return <>
    <PageHeading onIntake={() => setIntakeOpen(true)} onRefresh={() => void update()} refreshing={refreshing} />
    {demo && <div className="control-notice"><CircleAlert size={16} /><span>Demonstration data: intake and policy editors validate locally; production writes and secure document downloads require a live API.</span></div>}
    <div className="document-metrics">
      <div><span>In flight</span><strong>{counts.active}</strong><small>Queued or processing</small></div>
      <div className={counts.review ? 'attention' : ''}><span>Needs review</span><strong>{counts.review}</strong><small>Publication held</small></div>
      <div><span>Completed</span><strong>{counts.completed}</strong><small>Validated results</small></div>
      <div className={counts.failed ? 'failed' : ''}><span>Failed / rejected</span><strong>{counts.failed}</strong><small>Operator attention</small></div>
    </div>
    <div className="document-tabs" role="tablist" aria-label="Document intelligence views">{tabs.map(item => <button key={item.id} role="tab" aria-selected={tab === item.id} className={tab === item.id ? 'active' : ''} onClick={() => setTab(item.id)}>{item.label}<span>{item.count}</span></button>)}</div>
    {tab === 'jobs' && <JobsPanel jobs={jobs} selected={selectedJob} onSelect={setSelectedJob} onReview={openReview} />}
    {tab === 'review' && <ReviewPanel {...props} selected={selectedReview} onSelect={setSelectedReview} />}
    {tab === 'training' && <TrainingStudio {...props} />}
    {tab === 'schemas' && <SchemasPanel {...props} schemas={schemas} />}
    {tab === 'profiles' && <ProfilesPanel {...props} profiles={profiles} />}
    {intakeOpen && <IntakeDialog {...props} schemas={schemas} profiles={profiles} triggers={asList(data.documentTriggers)} onClose={() => setIntakeOpen(false)} />}
  </>
}

function JobsPanel({ jobs, selected, onSelect, onReview }: { jobs: ControlRecord[]; selected: string; onSelect: (id: string) => void; onReview: (id: string) => void }) {
  const [filter, setFilter] = useState('all')
  const shown = filter === 'all' ? jobs : jobs.filter(item => item.status === filter)
  const job = jobs.find(item => item.job_id === selected) || shown[0]
  return <>
    <div className="control-toolbar"><label>Status<select value={filter} onChange={event => setFilter(event.target.value)}><option value="all">All jobs</option>{['queued', 'processing', 'review_required', 'completed', 'failed', 'dead_letter', 'rejected'].map(value => <option key={value}>{value}</option>)}</select></label><span>{shown.length} durable jobs · shared JetStream consumers</span></div>
    {!jobs.length ? <Empty title="No document jobs" detail="Submit a PDF, DOCX, or DOC document to start an asynchronous intelligence job." /> : <div className="document-jobs-layout"><section className="control-panel document-job-list" aria-label="Document jobs">{shown.length ? shown.map(item => <button key={item.job_id} className={`document-job-row ${job?.job_id === item.job_id ? 'selected' : ''}`} onClick={() => onSelect(item.job_id)}><span className={`document-job-state ${item.status}`} /><span><strong>{item.document_id}</strong><small>{item.client_id || 'No client'} · {item.document_type || 'Unclassified'} · attempt {item.attempts}</small></span><Status>{item.status}</Status><time>{formatTime(item.updated_at)}</time><ChevronRight size={15} /></button>) : <Empty title="No jobs in this state" detail="Choose another status filter to inspect retained jobs." />}</section>
      <section className="control-panel document-job-detail">{job ? <><div className="section-heading"><div><p className="overline">DURABLE JOB</p><h2>{job.document_id}</h2><p>{job.job_id}</p></div><Status>{job.status}</Status></div><dl className="detail-grid document-job-facts"><div><dt>Client</dt><dd>{asText(job.client_id)}</dd></div><div><dt>Document type</dt><dd>{asText(job.document_type)}</dd></div><div><dt>Attempts</dt><dd>{job.attempts}</dd></div><div><dt>Schema</dt><dd>{asText(job.schema_id)}</dd></div><div><dt>Profile</dt><dd>{asText(job.profile_id)}</dd></div><div><dt>Source record</dt><dd>{asText(job.source_record_id)}</dd></div><div><dt>Created</dt><dd>{formatTime(job.created_at)}</dd></div><div><dt>Updated</dt><dd>{formatTime(job.updated_at)}</dd></div><div><dt>Result event</dt><dd>{asText(job.result_event_id, 'Held or unavailable')}</dd></div></dl>{job.error && <div className="document-error"><CircleAlert size={16} /><div><strong>Processing error</strong><p>{job.error}</p></div></div>}<div className="document-job-reference"><span>Content reference</span><code>{asText(job.document_ref)}</code><p>Events carry this SHA-256 reference, never document bytes.</p></div>{job.review_id && <div className="row-actions document-detail-actions"><button className="primary-button" onClick={() => onReview(job.review_id)}><FileCheck2 size={16} />Open held review</button></div>}</> : <Empty title="Select a job" detail="Inspect its policy, attempts, content reference, and result state." />}</section></div>}
  </>
}

function ReviewPanel({ data, selected, onSelect, ...props }: Props & { selected: string; onSelect: (id: string) => void }) {
  const reviews = asList(data.documents)
  const review = reviews.find(item => item.review_id === selected) || reviews[0]
  if (!reviews.length) return <Empty title="No document reviews" detail="Only fields that fail confidence or deterministic validation checks are held here; clean results publish without operator work." />
  return <div className="document-review-layout"><aside className="document-review-list" aria-label="Document review queue">{reviews.map(item => <button key={item.review_id} className={review?.review_id === item.review_id ? 'selected' : ''} onClick={() => onSelect(item.review_id)}><FileText size={17} /><span><strong>{item.document_id}</strong><small>{item.client_id || 'No client'} · {item.document_type || item.source_format}</small><small>{item.review_fields?.length || 0} affected fields · {percent(item.confidence)} overall confidence</small></span><Status>{item.status}</Status></button>)}</aside>{review && <ReviewDetail key={review.review_id} review={review} {...props} />}</div>
}

type SecureContent = { url: string; filename: string; mediaType: string }

function ReviewDetail({ review, client, demo, actor, run, notify }: { review: ControlRecord; client: BridgeClient | null; demo: boolean; actor: string; run: Run; notify: Notify }) {
  const evidence = (review.field_evidence || {}) as Record<string, ControlRecord>
  const issues = asList(review.validation_issues)
  const affected = Array.from(new Set<string>([...(Array.isArray(review.review_fields) ? review.review_fields : []), ...issues.filter(item => item.severity === 'error' && item.field).map(item => String(item.field))]))
  const [corrections, setCorrections] = useState<Record<string, string>>(() => Object.fromEntries(affected.map(name => {
    const item = evidence[name] || {}
    const value = review.corrected_fields?.[name] ?? item.value ?? review.fields?.[name] ?? item.raw_value ?? ''
    return [name, display(value)]
  })))
  const [aliases, setAliases] = useState<Record<string, string>>(() => Object.fromEntries(affected.map(name => [name, (review.alias_suggestions?.[name] || []).join(', ')])))
  const [resolution, setResolution] = useState('')
  const [busy, setBusy] = useState('')
  const [content, setContent] = useState<SecureContent | null>(null)
  const objectUrl = useRef('')
  useEffect(() => () => { if (objectUrl.current) URL.revokeObjectURL(objectUrl.current) }, [])

  async function execute(key: string, path: string, body: unknown, success: string) {
    setBusy(key)
    try { await run(path, body, success) } finally { setBusy('') }
  }
  async function saveCorrections() {
    const cleanAliases = Object.fromEntries(Object.entries(aliases).map(([key, value]) => [key, value.split(',').map(item => item.trim()).filter(Boolean)]).filter(([, value]) => value.length))
    if (demo) { notify('Demo corrections validated; no review or mapping draft was changed'); return }
    await execute('save', `/documents/${review.review_id}/correct`, { fields: corrections, aliases: cleanAliases, actor }, 'Corrections saved and canonical values revalidated')
  }
  async function openContent(preview: boolean, download = false) {
    if (!client || demo) return
    setBusy(download ? 'download' : 'preview')
    try {
      const result = await client.documentContent(review.review_id, preview)
      const url = URL.createObjectURL(result.blob)
      if (download) {
        const anchor = document.createElement('a')
        anchor.href = url; anchor.download = result.filename; anchor.click()
        window.setTimeout(() => URL.revokeObjectURL(url), 1000)
        notify('Original document downloaded securely')
      } else {
        if (objectUrl.current) URL.revokeObjectURL(objectUrl.current)
        objectUrl.current = url
        setContent({ url, filename: result.filename, mediaType: result.mediaType })
      }
    } catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
    finally { setBusy('') }
  }
  const actionable = ['pending', 'corrected'].includes(review.status)
  const validEntries = Object.entries(evidence)

  return <section className="control-panel document-review-detail"><div className="section-heading"><div><p className="overline">{review.client_id || 'UNASSIGNED CLIENT'} / {review.document_type || review.source_format}</p><h2>{review.document_id}</h2><p>{review.source} · {review.source_record_id || 'No source record'} · {review.page_count || 0} pages</p></div><Status>{review.status}</Status></div>
    <div className="document-facts document-review-facts"><div><span>Overall confidence</span><strong>{percent(review.confidence)}</strong></div><div><span>Exact policy</span><strong>{asText(review.schema_id)}{review.schema_version ? ` v${review.schema_version}` : ''}</strong><small>{asText(review.profile_id)}{review.profile_version ? ` v${review.profile_version}` : ''}</small></div><div><span>Extraction route</span><strong>{(review.engines || []).join(' → ') || review.source_format}</strong><small>{review.sha256 ? `${review.sha256.slice(0, 16)}…` : 'Content-addressed original'}</small></div></div>
    <div className="document-content-actions"><span><ShieldCheck size={15} />Authenticated, no-store content retrieval</span><div className="row-actions"><button className="secondary-button compact" disabled={demo || busy !== ''} title={demo ? 'Connect a live API to retrieve document content' : review.preview_path ? 'Open the generated fixed-layout preview' : 'Open the repository original when browser-renderable'} onClick={() => void openContent(true)}>{busy === 'preview' ? <LoaderCircle size={15} className="spin" /> : <Eye size={15} />}Open preview</button><button className="secondary-button compact" disabled={demo || busy !== ''} onClick={() => void openContent(false, true)}>{busy === 'download' ? <LoaderCircle size={15} className="spin" /> : <Download size={15} />}Original</button></div></div>
    {content && <div className="document-preview"><div><strong>{content.filename}</strong><button className="icon-button" onClick={() => setContent(null)} aria-label="Close document preview"><X size={17} /></button></div>{content.mediaType.includes('pdf') ? <iframe title={`Preview of ${review.document_id}`} src={content.url} /> : content.mediaType.startsWith('image/') ? <img src={content.url} alt={`Preview of ${review.document_id}`} /> : <p>This format cannot be rendered inline. <a href={content.url} download={content.filename}>Download the retrieved content</a>.</p>}</div>}
    {issues.length > 0 && <div className="document-issues"><div className="document-section-title"><h3>Validation findings</h3><span>{issues.filter(item => item.severity === 'error').length} blocking · {issues.filter(item => item.severity === 'warning').length} warnings</span></div>{issues.map((issue, index) => <div className={`document-issue ${issue.severity}`} key={`${issue.code}-${issue.field}-${index}`}><CircleAlert size={15} /><div><strong>{issue.field || 'Document'} · {issue.code}</strong><p>{issue.message}</p></div><span>{issue.severity}</span></div>)}</div>}
    <div className="document-corrections"><div className="document-section-title"><div><h3>Affected-field review</h3><p>Correct only unresolved, low-confidence, ambiguous, or invalid fields. Values are normalized and all rules run again before approval.</p></div><span>{affected.length} fields</span></div>{affected.length ? affected.map(name => {
      const item = evidence[name] || {}
      const source = item.evidence || {}
      return <article className="document-field-review" key={name}><div className="document-field-heading"><div><code>{name}</code><Status>{item.status || 'unresolved'}</Status></div><span>{percent(item.confidence)} confidence</span></div><div className="document-field-grid"><label>Reviewed value<input value={corrections[name] || ''} disabled={!actionable} onChange={event => setCorrections(values => ({ ...values, [name]: event.target.value }))} placeholder="Enter the corrected canonical value" /></label><label>Suggest client aliases<input value={aliases[name] || ''} disabled={!actionable} onChange={event => setAliases(values => ({ ...values, [name]: event.target.value }))} placeholder="Comma-separated source labels" /></label></div><div className="document-evidence"><div><span>Source label</span><strong>{asText(source.source_label)}</strong></div><div><span>Page / method</span><strong>{source.page ? `Page ${source.page}` : 'Page unavailable'} · {asText(source.method)}</strong></div><div><span>Raw extraction</span><strong>{asText(display(item.raw_value))}</strong></div>{source.bounding_box?.length === 4 && <div><span>Bounding box</span><code>{source.bounding_box.join(', ')}</code></div>}{source.excerpt && <blockquote>{source.excerpt}</blockquote>}{source.source_label && actionable && <button className="text-button" onClick={() => setAliases(values => ({ ...values, [name]: Array.from(new Set([...values[name]?.split(',').map(item => item.trim()).filter(Boolean) || [], source.source_label])).join(', ') }))}><Plus size={14} />Use “{source.source_label}” as an alias suggestion</button>}</div></article>
    }) : <div className="document-all-clear"><Check size={18} /><span>No affected fields. All required values passed deterministic validation.</span></div>}</div>
    {actionable && <div className="document-review-actions"><div><button className="secondary-button" disabled={busy !== '' || (!affected.length && !Object.values(aliases).some(Boolean))} onClick={() => void saveCorrections()}>{busy === 'save' ? <LoaderCircle size={16} className="spin" /> : <Save size={16} />}Save & revalidate</button><button className="primary-button" disabled={demo || busy !== '' || issues.some(item => item.severity === 'error')} title={issues.some(item => item.severity === 'error') ? 'Save corrections first; blocking validation errors must be cleared' : 'Approve the validated canonical result'} onClick={() => void execute('approve', `/documents/${review.review_id}/approve`, { publish: true, actor }, 'Document approved and result event published')}>{busy === 'approve' ? <LoaderCircle size={16} className="spin" /> : <Check size={16} />}Approve & publish</button></div><div className="document-reject"><input aria-label="Document rejection reason" placeholder="Reason for rejection" value={resolution} onChange={event => setResolution(event.target.value)} maxLength={2000} /><button className="danger-button" disabled={demo || busy !== '' || !resolution.trim()} onClick={() => void execute('reject', `/documents/${review.review_id}/reject`, { resolution, actor }, 'Document rejected without publication')}>Reject without publishing</button></div></div>}
    <details className="document-canonical"><summary>Canonical output and evidence · {validEntries.length} fields</summary><div className="document-canonical-table">{validEntries.map(([name, item]) => <div key={name}><code>{name}</code><strong>{asText(display(review.corrected_fields?.[name] ?? item.value ?? review.fields?.[name]))}</strong><span>{asText(item.evidence?.source_label)} · {item.evidence?.page ? `p.${item.evidence.page}` : 'no page'}</span><Status>{item.status}</Status></div>)}</div></details>
    {(review.unmapped_labels?.length > 0 || review.mapping_draft_id) && <div className="document-learning"><ShieldCheck size={17} /><div><strong>Governed terminology learning</strong>{review.unmapped_labels?.length > 0 && <p>Unmapped labels remain visible rather than being guessed: {review.unmapped_labels.join(', ')}</p>}<p>{review.mapping_draft_id ? `Correction-created profile draft: ${review.mapping_draft_id}. It is not active until a different approver activates it.` : 'Approved alias suggestions create a draft client profile only; production mappings never change automatically.'}</p></div></div>}
  </section>
}

const schemaTemplate = {
  schema_id: 'invoice-canonical', name: 'Canonical invoice', document_type: 'invoice',
  fields: [
    { name: 'invoice_number', aliases: ['invoice no', 'bill number'], data_type: 'string', required: true },
    { name: 'invoice_date', aliases: ['date of issue'], data_type: 'date', required: true },
    { name: 'subtotal', aliases: ['net amount'], data_type: 'number', required: true, minimum: 0 },
    { name: 'tax', aliases: ['vat', 'tax amount'], data_type: 'number', required: true, minimum: 0 },
    { name: 'total', aliases: ['amount payable', 'grand total'], data_type: 'number', required: true, minimum: 0 },
  ],
  cross_field_rules: [{ kind: 'sum_equals', fields: ['subtotal', 'tax'], target: 'total', tolerance: 0.01 }],
}
const profileTemplate = {
  profile_id: 'acme-invoice', client_id: 'acme', document_type: 'invoice',
  aliases: { invoice_number: ['Inv #'], total: ['Balance due', 'Amount payable'] },
  required_fields: ['invoice_number', 'total'], date_formats: ['%d %b %Y'],
  examples: [{ excerpt: 'Inv # INV-1001 Balance due $420.00', fields: { invoice_number: 'INV-1001', total: 420 } }],
}

function parsePolicy(source: string): ControlRecord {
  const value = JSON.parse(source)
  if (!value || Array.isArray(value) || typeof value !== 'object') throw new Error('Policy must be a JSON object')
  return value
}

function SchemasPanel({ schemas, demo, actor, run, notify }: Props & { schemas: ControlRecord[] }) {
  const [editing, setEditing] = useState(false)
  const [source, setSource] = useState(JSON.stringify(schemaTemplate, null, 2))
  const [busy, setBusy] = useState(false)
  const ordered = [...schemas].sort((a, b) => `${a.schema_id}-${a.version}`.localeCompare(`${b.schema_id}-${b.version}`))
  function nextDraft(schema: ControlRecord) {
    const value = { ...schema }
    ;['version', 'status', 'created_by', 'approved_by', 'created_at'].forEach(key => delete value[key])
    setSource(JSON.stringify(value, null, 2)); setEditing(true)
  }
  async function create() {
    setBusy(true)
    try {
      const body = parsePolicy(source)
      delete body.status; delete body.approved_by; body.created_by = actor
      if (demo) notify('Demo schema is structurally valid JSON; connect a live API for schema validation and persistence')
      else {
        const result = await run('/documents/schemas', body, 'Canonical schema draft created')
        if (result) setEditing(false)
      }
    } catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
    finally { setBusy(false) }
  }
  return <><div className="control-toolbar"><div><strong>Business meaning, independent of client labels</strong><p className="toolbar-copy">Fields define canonical names, types, aliases, constraints, and cross-field rules.</p></div><button className="primary-button compact" onClick={() => { setSource(JSON.stringify(schemaTemplate, null, 2)); setEditing(value => !value) }}><Plus size={15} />{editing ? 'Close editor' : 'New schema draft'}</button></div>
    {editing && <section className="control-panel document-policy-editor"><div className="section-heading"><div><h2>Create an immutable schema draft</h2><p>Reuse a schema ID without a version to create its next revision. Activation requires a different approver.</p></div></div><label className="json-input">Schema definition<textarea rows={22} value={source} onChange={event => setSource(event.target.value)} spellCheck={false} /></label><div className="row-actions"><button className="primary-button" disabled={busy} onClick={() => void create()}>{busy ? <LoaderCircle size={16} className="spin" /> : <Save size={16} />}Validate & save draft</button></div></section>}
    {!ordered.length ? <Empty title="No canonical schemas" detail="Create a schema before configuring client aliases or submitting governed extraction work." /> : <div className="document-policy-grid">{ordered.map(schema => <article className="control-panel document-policy-card" key={`${schema.schema_id}-v${schema.version}`}><div className="document-policy-heading"><div><p className="overline">{schema.document_type}</p><h2>{schema.name}</h2><code>{schema.schema_id} · v{schema.version}</code></div><Status>{schema.status}</Status></div><div className="document-policy-meta"><span>{schema.fields?.length || 0} canonical fields</span><span>{schema.cross_field_rules?.length || 0} cross-field rules</span><span>{formatTime(schema.created_at)}</span></div><div className="document-schema-fields">{(schema.fields || []).map((field: ControlRecord) => <div key={field.name}><div><code>{field.name}</code>{field.required && <span>required</span>}</div><strong>{field.data_type}</strong><p>{field.aliases?.length ? `Aliases: ${field.aliases.join(', ')}` : 'No default aliases'}</p></div>)}</div>{schema.cross_field_rules?.length > 0 && <details><summary>Cross-field validation</summary><pre>{JSON.stringify(schema.cross_field_rules, null, 2)}</pre></details>}<div className="document-policy-audit"><span>Creator: {asText(who(schema.created_by))}</span><span>Approver: {asText(who(schema.approved_by), 'Pending')}</span></div><div className="row-actions"><button className="secondary-button compact" onClick={() => nextDraft(schema)}>Use as next draft</button>{schema.status === 'draft' && <button className="primary-button compact" disabled={demo} title={demo ? 'Connect a live API to activate policies' : 'The approver must differ from the creator'} onClick={() => void run(`/documents/schemas/${schema.schema_id}/activate`, { version: schema.version, actor }, `Schema ${schema.schema_id} v${schema.version} activated`)}><Check size={15} />Activate v{schema.version}</button>}</div></article>)}</div>}
  </>
}

function ProfilesPanel({ profiles, demo, actor, run, notify }: Props & { profiles: ControlRecord[] }) {
  const [editing, setEditing] = useState(false)
  const [source, setSource] = useState(JSON.stringify(profileTemplate, null, 2))
  const [busy, setBusy] = useState(false)
  const ordered = [...profiles].sort((a, b) => `${a.profile_id}-${a.version}`.localeCompare(`${b.profile_id}-${b.version}`))
  function nextDraft(profile: ControlRecord) {
    const value = { ...profile }
    ;['version', 'status', 'created_by', 'approved_by', 'created_at', 'based_on'].forEach(key => delete value[key])
    setSource(JSON.stringify(value, null, 2)); setEditing(true)
  }
  async function create() {
    setBusy(true)
    try {
      const body = parsePolicy(source)
      delete body.status; delete body.approved_by; body.created_by = actor
      if (demo) notify('Demo profile is structurally valid JSON; connect a live API for canonical-field validation and persistence')
      else {
        const result = await run('/documents/profiles', body, 'Client mapping profile draft created')
        if (result) setEditing(false)
      }
    } catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
    finally { setBusy(false) }
  }
  return <><div className="control-toolbar"><div><strong>Client terminology and extraction examples</strong><p className="toolbar-copy">Profiles add aliases, required fields, date formats, and approved examples without changing canonical schemas.</p></div><button className="primary-button compact" onClick={() => { setSource(JSON.stringify(profileTemplate, null, 2)); setEditing(value => !value) }}><Plus size={15} />{editing ? 'Close editor' : 'New profile draft'}</button></div>
    {editing && <section className="control-panel document-policy-editor"><div className="section-heading"><div><h2>Create an immutable client profile draft</h2><p>Canonical fields must exist in a schema for this document type. Drafts never affect execution until activated.</p></div></div><label className="json-input">Mapping profile<textarea rows={22} value={source} onChange={event => setSource(event.target.value)} spellCheck={false} /></label><div className="row-actions"><button className="primary-button" disabled={busy} onClick={() => void create()}>{busy ? <LoaderCircle size={16} className="spin" /> : <Save size={16} />}Validate & save draft</button></div></section>}
    {!ordered.length ? <Empty title="No client mapping profiles" detail="Create a canonical schema first, then add client-specific labels and approved examples." /> : <div className="document-policy-grid">{ordered.map(profile => <article className="control-panel document-policy-card" key={`${profile.profile_id}-v${profile.version}`}><div className="document-policy-heading"><div><p className="overline">{profile.client_id} / {profile.document_type}</p><h2>{profile.profile_id}</h2><code>Version {profile.version}{profile.based_on ? ` · learned from ${profile.based_on}` : ''}</code></div><Status>{profile.status}</Status></div><div className="document-policy-meta"><span>{Object.keys(profile.aliases || {}).length} aliased fields</span><span>{profile.required_fields?.length || 0} required overrides</span><span>{profile.examples?.length || 0} approved examples</span></div><div className="document-alias-list">{Object.entries(profile.aliases || {}).map(([field, values]) => <div key={field}><code>{field}</code><span>{(values as string[]).join(' · ')}</span></div>)}</div>{profile.date_formats?.length > 0 && <p className="document-date-formats">Date formats: {(profile.date_formats as string[]).join(', ')}</p>}{profile.examples?.length > 0 && <details><summary>Approved semantic examples</summary><pre>{JSON.stringify(profile.examples, null, 2)}</pre></details>}<div className="document-policy-audit"><span>Creator: {asText(who(profile.created_by))}</span><span>Approver: {asText(who(profile.approved_by), 'Pending')}</span></div><div className="row-actions"><button className="secondary-button compact" onClick={() => nextDraft(profile)}>Use as next draft</button>{profile.status === 'draft' && <button className="primary-button compact" disabled={demo} title={demo ? 'Connect a live API to activate policies' : 'The approver must differ from the creator'} onClick={() => void run(`/documents/profiles/${profile.profile_id}/activate`, { version: profile.version, actor }, `Profile ${profile.profile_id} v${profile.version} activated`)}><Check size={15} />Activate v{profile.version}</button>}</div></article>)}</div>}
  </>
}

async function encodeDocument(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer())
  let binary = ''
  for (let offset = 0; offset < bytes.length; offset += 32768) binary += String.fromCharCode(...bytes.subarray(offset, offset + 32768))
  return btoa(binary)
}

function IntakeDialog({ demo, notify, run, schemas, profiles, triggers, onClose }: Props & { schemas: ControlRecord[]; profiles: ControlRecord[]; triggers: ControlRecord[]; onClose: () => void }) {
  // the sources the server will accept, from its document triggers (older servers without the list: the two built-in apps)
  const sources: ControlRecord[] = triggers.length ? triggers : [{ source: 'custom_app', event_type: 'document.uploaded' }, { source: 'salesforce', event_type: 'document.uploaded' }]
  const activeSchemas = schemas.filter(item => item.status === 'active')
  const activeProfiles = profiles.filter(item => item.status === 'active')
  const [file, setFile] = useState<File | null>(null)
  const [recordId, setRecordId] = useState('')
  const [clientId, setClientId] = useState('')
  const [schemaId, setSchemaId] = useState(activeSchemas[0]?.schema_id || '')
  const [documentType, setDocumentType] = useState(activeSchemas[0]?.document_type || 'invoice')
  const [profileId, setProfileId] = useState('')
  const [source, setSource] = useState(String(sources[0].source))
  const [eventType, setEventType] = useState(String(sources[0].event_type || 'document.uploaded'))
  const [busy, setBusy] = useState(false)
  const matchingProfiles = activeProfiles.filter(item => item.document_type === documentType && (!clientId || item.client_id === clientId))

  async function submit(event: React.FormEvent) {
    event.preventDefault()
    if (!file) { notify('Choose a PDF, DOCX, or DOC document', 'error'); return }
    if (!/\.(pdf|docx|doc)$/i.test(file.name)) { notify('Only PDF, DOCX, and DOC files are supported', 'error'); return }
    if (file.size > 64 * 1024 * 1024) { notify('The console intake limit is 64 MiB; the server may enforce a smaller document limit', 'error'); return }
    setBusy(true)
    try {
      const content = await encodeDocument(file)
      const body: ControlRecord = {
        source, event_type: eventType, record_id: recordId, content_base64: content,
        client_id: clientId, document_type: documentType,
        // name the job, its review and inbox task after the file (e.g. INV-2041), not a generated id
        document_id: file.name.replace(/\.[^.]+$/, '').replace(/[^a-zA-Z0-9_.-]/g, '_').slice(0, 200) || undefined,
      }
      if (schemaId) body.schema_id = schemaId
      if (profileId) body.profile_id = profileId
      if (demo) {
        notify(`Demo intake validated: ${file.name} is ready for ${documentType} processing`)
        onClose()
      } else {
        const result = await run('/documents/intake', body, 'Document stored by content hash and queued asynchronously')
        if (result) onClose()
      }
    } catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
    finally { setBusy(false) }
  }

  return <div className="modal-backdrop" onMouseDown={event => { if (event.target === event.currentTarget && !busy) onClose() }}><section className="modal document-intake-modal" role="dialog" aria-modal="true" aria-label="Submit document for intelligence"><div className="modal-heading"><div><p className="overline">ASYNCHRONOUS INTAKE</p><h2>Submit document</h2></div><button className="icon-button" disabled={busy} onClick={onClose} aria-label="Close dialog"><X size={20} /></button></div><form onSubmit={submit}><p className="modal-intro">The document is stored once by SHA-256. JetStream receives only its reference and routing metadata, keeping browser/RPA workers responsive.</p><label className="document-file-drop"><input type="file" accept=".pdf,.docx,.doc,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/msword" required onChange={event => setFile(event.target.files?.[0] || null)} /><Upload size={24} /><strong>{file ? file.name : 'Choose PDF or Word document'}</strong><span>{file ? `${(file.size / 1024).toFixed(1)} KiB · ${file.name.split('.').pop()?.toUpperCase()}` : 'PDF, DOCX, or legacy DOC · signature checked server-side'}</span></label><div className="form-grid"><label>Source system<select value={source} onChange={event => { const picked = sources.find(item => item.source === event.target.value); setSource(event.target.value); if (picked?.event_type) setEventType(String(picked.event_type)) }}>{sources.map(item => <option key={`${item.source}-${item.event_type}`} value={String(item.source)}>{String(item.source)}</option>)}</select></label><label>Source record ID<input value={recordId} onChange={event => setRecordId(event.target.value)} required maxLength={200} placeholder="e.g. CUS-1042" /></label><label>Client ID<input value={clientId} onChange={event => { setClientId(event.target.value); setProfileId('') }} required maxLength={100} pattern="[a-zA-Z0-9_\-]+" placeholder="e.g. acme" /></label><label>Document type<input value={documentType} onChange={event => { setDocumentType(event.target.value); setProfileId('') }} required maxLength={100} pattern="[a-z][a-z0-9_\-]*" placeholder="invoice" /></label><label>Canonical schema<select value={schemaId} onChange={event => { setSchemaId(event.target.value); const schema = activeSchemas.find(item => item.schema_id === event.target.value); if (schema) setDocumentType(schema.document_type); setProfileId('') }}><option value="">Resolve by document type</option>{activeSchemas.filter((item, index, items) => items.findIndex(candidate => candidate.schema_id === item.schema_id) === index).map(item => <option key={item.schema_id} value={item.schema_id}>{item.schema_id} · v{item.version} active</option>)}</select></label><label>Client profile<select value={profileId} onChange={event => setProfileId(event.target.value)}><option value="">Resolve by client and type</option>{matchingProfiles.map(item => <option key={`${item.profile_id}-v${item.version}`} value={item.profile_id}>{item.profile_id} · v{item.version} active</option>)}</select></label></div><label className="document-event-type">Trigger event type<input value={eventType} onChange={event => setEventType(event.target.value)} required maxLength={200} /></label><div className="document-intake-note"><ShieldCheck size={17} /><p>Only active policies execute. If no policy is explicitly selected, the control plane resolves the active schema and client profile. Missing or inactive policies are rejected without consuming OCR/VLM resources.</p></div><div className="modal-actions"><button type="button" className="secondary-button" disabled={busy} onClick={onClose}>Cancel</button><button type="submit" className="primary-button" disabled={busy || !file}>{busy ? <LoaderCircle size={16} className="spin" /> : <Upload size={16} />}{busy ? 'Encoding & submitting…' : 'Store & queue document'}</button></div></form></section></div>
}
