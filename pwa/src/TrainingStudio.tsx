import { useEffect, useRef, useState } from 'react'
import {
  BookOpenCheck, Check, ChevronRight, CircleAlert, Eye, FilePlus2, FileText,
  FlaskConical, GraduationCap, LoaderCircle, Plus, Save, ShieldCheck, Trash2, Upload, X,
} from 'lucide-react'
import type { BridgeClient, ControlData, ControlRecord } from '@/lib/bridge-api'
import { who } from './lib/people'

type Notify = (message: string, tone?: 'success' | 'error') => void
type Run = (path: string, body: unknown, success: string) => Promise<Record<string, any> | null>
interface Props {
  data: ControlData; client: BridgeClient | null; demo: boolean; actor: string
  notify: Notify; refresh: () => Promise<void>; run: Run
}
type Mode = 'samples' | 'evaluate' | 'schema'
const pretty = (value: unknown) => value === undefined || value === null ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value)
const percent = (value: unknown) => `${(Number(value || 0) * 100).toFixed(1)}%`
const time = (value?: string) => value ? new Intl.DateTimeFormat('en', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }).format(new Date(value)) : '—'
const hasAnnotations = (sample: ControlRecord) => Object.keys(sample.expected_fields || {}).length > 0 || (sample.absent_fields || []).length > 0

async function encodeFile(file: File) {
  const bytes = new Uint8Array(await file.arrayBuffer())
  let binary = ''
  for (let offset = 0; offset < bytes.length; offset += 32768) binary += String.fromCharCode(...bytes.subarray(offset, offset + 32768))
  return btoa(binary)
}

function Empty({ title, detail }: { title: string; detail: string }) {
  return <div className="control-empty"><GraduationCap size={24} /><strong>{title}</strong><p>{detail}</p></div>
}

export default function TrainingStudio(props: Props) {
  const { data } = props
  const [mode, setMode] = useState<Mode>('samples')
  const [uploadOpen, setUploadOpen] = useState(false)
  const [selected, setSelected] = useState(data.trainingSamples[0]?.sample_id || '')
  const samples = data.trainingSamples || []
  useEffect(() => {
    if (!samples.some(item => item.sample_id === selected)) setSelected(samples[0]?.sample_id || '')
  }, [samples, selected])
  const sample = samples.find(item => item.sample_id === selected)
  const annotated = samples.filter(hasAnnotations).length
  const heldOut = samples.filter(item => item.split === 'evaluation').length

  return <div className="training-studio">
    <div className="training-intro"><div><GraduationCap size={22} /><span><strong>Document Training Studio</strong><small>Teach schemas, client terminology, and examples through governed corrections—not automatic production learning or model-weight training.</small></span></div><div className="row-actions"><button className="secondary-button compact" onClick={() => setMode('schema')}><FilePlus2 size={15} />Define canonical fields</button><button className="primary-button compact" onClick={() => { setMode('samples'); setUploadOpen(value => !value) }}><Upload size={15} />{uploadOpen ? 'Close upload' : 'Add sample'}</button></div></div>
    <div className="training-flow" role="tablist" aria-label="Training workflow">
      <button role="tab" aria-selected={mode === 'schema'} className={mode === 'schema' ? 'active' : ''} onClick={() => setMode('schema')}><span>01</span><div><strong>Define meaning</strong><small>Canonical fields & constraints</small></div></button>
      <button role="tab" aria-selected={mode === 'samples'} className={mode === 'samples' ? 'active' : ''} onClick={() => setMode('samples')}><span>02</span><div><strong>Teach with evidence</strong><small>{annotated}/{samples.length} samples annotated</small></div></button>
      <button role="tab" aria-selected={mode === 'evaluate'} className={mode === 'evaluate' ? 'active' : ''} onClick={() => setMode('evaluate')}><span>03</span><div><strong>Evaluate & release</strong><small>{heldOut} held-out · {data.documentEvaluations.length} evaluations</small></div></button>
    </div>
    {mode === 'schema' && <SchemaBuilder {...props} />}
    {mode === 'samples' && <>{uploadOpen && <SampleUpload {...props} onClose={() => setUploadOpen(false)} />}{samples.length ? <div className="training-sample-layout"><aside className="training-sample-list" aria-label="Training samples">{samples.map(item => <button key={item.sample_id} className={sample?.sample_id === item.sample_id ? 'selected' : ''} onClick={() => setSelected(item.sample_id)}><FileText size={17} /><span><strong>{item.filename}</strong><small>{item.client_id} / {item.document_type} · profile v{item.profile_version}</small><small>{hasAnnotations(item) ? 'Annotated' : 'Needs annotation'} · {time(item.updated_at)}</small></span><span className={`control-pill ${item.status}`}>{item.split}</span><ChevronRight size={15} /></button>)}</aside>{sample && <SampleAnnotation key={sample.sample_id} {...props} sample={sample} />}</div> : <Empty title="No representative documents" detail="Define a canonical schema and client profile, then add separate training and evaluation samples." />}</>}
    {mode === 'evaluate' && <EvaluationWorkspace {...props} />}
  </div>
}

function SchemaBuilder({ data, demo, actor, run, notify }: Props) {
  const latest = [...data.documentSchemas].sort((a, b) => Number(b.version) - Number(a.version))[0]
  const [form, setForm] = useState({ schema_id: 'invoice-canonical', name: 'Canonical invoice', document_type: 'invoice' })
  const [fields, setFields] = useState<ControlRecord[]>(latest?.fields?.length ? latest.fields.map((field: ControlRecord) => ({ ...field, aliases: [...(field.aliases || [])] })) : [
    { name: 'invoice_number', aliases: ['invoice no'], data_type: 'string', required: true },
    { name: 'invoice_date', aliases: ['date of issue'], data_type: 'date', required: true },
    { name: 'total', aliases: ['amount payable'], data_type: 'number', required: true, minimum: 0 },
  ])
  const [busy, setBusy] = useState(false)
  function update(index: number, key: string, value: unknown) { setFields(items => items.map((item, position) => position === index ? { ...item, [key]: value } : item)) }
  async function save(event: React.FormEvent) {
    event.preventDefault()
    if (!fields.length || fields.some(field => !/^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$/.test(field.name))) { notify('Every canonical field needs a valid lowercase dotted name', 'error'); return }
    if (new Set(fields.map(field => field.name)).size !== fields.length) { notify('Canonical field names must be unique', 'error'); return }
    setBusy(true)
    try {
      const body = { ...form, fields: fields.map(field => ({ ...field, aliases: typeof field.aliases === 'string' ? field.aliases.split(',').map(item => item.trim()).filter(Boolean) : field.aliases })), cross_field_rules: latest?.schema_id === form.schema_id ? latest.cross_field_rules || [] : [], created_by: actor }
      if (demo) notify('Demo canonical fields validated; no schema was persisted')
      else await run('/documents/schemas', body, 'Visual canonical schema draft created')
    } finally { setBusy(false) }
  }
  return <form className="control-panel schema-builder" onSubmit={event => void save(event)}><div className="section-heading"><div><p className="overline">CANONICAL CONTRACT</p><h2>Define what the business needs</h2><p>Client-specific labels remain aliases; these stable field names are what downstream actions consume.</p></div><BookOpenCheck size={22} /></div><div className="schema-builder-meta"><label>Schema ID<input required pattern="[a-zA-Z0-9_\-]+" value={form.schema_id} onChange={event => setForm({ ...form, schema_id: event.target.value })} /></label><label>Display name<input required value={form.name} onChange={event => setForm({ ...form, name: event.target.value })} /></label><label>Document type<input required pattern="[a-z][a-z0-9_\-]*" value={form.document_type} onChange={event => setForm({ ...form, document_type: event.target.value })} /></label></div><div className="canonical-editor-head"><span>Canonical field</span><span>Type</span><span>Default aliases</span><span>Required</span><span /></div>{fields.map((field, index) => <div className="canonical-editor-row" key={index}><input aria-label={`Field ${index + 1} name`} required value={field.name} onChange={event => update(index, 'name', event.target.value)} placeholder="invoice_number" /><select aria-label={`${field.name} data type`} value={field.data_type || 'string'} onChange={event => update(index, 'data_type', event.target.value)}>{['string', 'integer', 'number', 'boolean', 'date', 'datetime', 'email'].map(value => <option key={value}>{value}</option>)}</select><input aria-label={`${field.name} aliases`} value={Array.isArray(field.aliases) ? field.aliases.join(', ') : field.aliases} onChange={event => update(index, 'aliases', event.target.value)} placeholder="Comma-separated labels" /><label className="check-label"><input type="checkbox" checked={!!field.required} onChange={event => update(index, 'required', event.target.checked)} />Required</label><button type="button" className="icon-button" aria-label={`Remove ${field.name}`} onClick={() => setFields(items => items.filter((_, position) => position !== index))}><Trash2 size={15} /></button></div>)}<div className="schema-builder-actions"><button type="button" className="text-button" onClick={() => setFields(items => [...items, { name: '', aliases: [], data_type: 'string', required: false }])}><Plus size={15} />Add canonical field</button><button className="primary-button" disabled={busy}>{busy ? <LoaderCircle size={16} className="spin" /> : <Save size={16} />}Save immutable draft</button></div><p className="training-footnote"><ShieldCheck size={14} />Reusing a schema ID creates its next draft version. A different approver activates it from Canonical schemas.</p></form>
}

function SampleUpload({ data, demo, run, notify, onClose }: Props & { onClose: () => void }) {
  const activeSchemas = data.documentSchemas.filter(item => item.status === 'active')
  const [file, setFile] = useState<File | null>(null)
  const [schemaKey, setSchemaKey] = useState(activeSchemas[0] ? `${activeSchemas[0].schema_id}:${activeSchemas[0].version}` : '')
  const schema = activeSchemas.find(item => `${item.schema_id}:${item.version}` === schemaKey) || activeSchemas[0]
  const [clientId, setClientId] = useState('acme')
  const profiles = data.documentProfiles.filter(item => item.status === 'active' && item.document_type === schema?.document_type && item.client_id === clientId)
  const [profileKey, setProfileKey] = useState('')
  const [split, setSplit] = useState('training')
  const [busy, setBusy] = useState(false)
  const profile = profiles.find(item => `${item.profile_id}:${item.version}` === profileKey) || profiles[0]
  async function submit(event: React.FormEvent) {
    event.preventDefault()
    if (!file || !schema || !profile) { notify('Choose a document, active schema, and matching active client profile', 'error'); return }
    if (!/\.(pdf|docx|doc)$/i.test(file.name)) { notify('Only PDF, DOCX, and DOC samples are supported', 'error'); return }
    setBusy(true)
    try {
      const body = { content_base64: await encodeFile(file), filename: file.name, client_id: clientId, document_type: schema.document_type, schema_id: schema.schema_id, schema_version: schema.version, profile_id: profile.profile_id, profile_version: profile.version, split }
      if (demo) { notify('Demo sample validated locally; no content was uploaded'); onClose() }
      else { const result = await run('/documents/training/samples', body, 'Sample securely stored and extracted without publishing events'); if (result) onClose() }
    } catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
    finally { setBusy(false) }
  }
  return <form className="control-panel training-upload" onSubmit={event => void submit(event)}><div className="section-heading"><div><h2>Add a representative document</h2><p>Use training samples for learning; reserve unseen documents for the evaluation split.</p></div><button type="button" className="icon-button" onClick={onClose} aria-label="Close sample upload"><X size={17} /></button></div><div className="training-upload-grid"><label className="document-file-drop"><input type="file" required accept=".pdf,.docx,.doc,application/pdf,application/msword,application/vnd.openxmlformats-officedocument.wordprocessingml.document" onChange={event => setFile(event.target.files?.[0] || null)} /><Upload size={22} /><strong>{file?.name || 'Choose PDF or Word sample'}</strong><span>{file ? `${(file.size / 1024).toFixed(1)} KiB` : 'Signature and size checked server-side'}</span></label><div className="form-stack"><label>Active canonical schema<select required value={schemaKey} onChange={event => { setSchemaKey(event.target.value); setProfileKey('') }}>{activeSchemas.map(item => <option key={`${item.schema_id}:${item.version}`} value={`${item.schema_id}:${item.version}`}>{item.name} · v{item.version}</option>)}</select></label><label>Client ID<input required pattern="[a-zA-Z0-9_\-]+" value={clientId} onChange={event => { setClientId(event.target.value); setProfileKey('') }} /></label><label>Active client profile<select required value={profile ? `${profile.profile_id}:${profile.version}` : ''} onChange={event => setProfileKey(event.target.value)}><option value="" disabled>{profiles.length ? 'Choose profile' : 'No matching active profile'}</option>{profiles.map(item => <option key={`${item.profile_id}:${item.version}`} value={`${item.profile_id}:${item.version}`}>{item.profile_id} · v{item.version}</option>)}</select></label><label>Dataset split<select value={split} onChange={event => setSplit(event.target.value)}><option value="training">Training · learn aliases and examples</option><option value="evaluation">Evaluation · held-out scoring only</option></select></label><button className="primary-button" disabled={busy || !schema || !profile}>{busy ? <LoaderCircle size={16} className="spin" /> : <FlaskConical size={16} />}Store & run extraction</button></div></div></form>
}

function SampleAnnotation({ sample, data, client, demo, actor, run, notify }: Props & { sample: ControlRecord }) {
  const schema = data.documentSchemas.find(item => item.schema_id === sample.schema_id && item.version === sample.schema_version) || data.documentSchemas.find(item => item.schema_id === sample.schema_id)
  const fields = schema?.fields || []
  const [expected, setExpected] = useState<Record<string, string>>(() => Object.fromEntries(fields.map((field: ControlRecord) => [field.name, pretty(sample.expected_fields?.[field.name] ?? sample.extracted_fields?.[field.name])])))
  const [accepted, setAccepted] = useState<Record<string, string>>(() => Object.fromEntries(fields.map((field: ControlRecord) => [field.name, (sample.accepted_aliases?.[field.name] || sample.alias_suggestions?.[field.name] || []).join(', ')])))
  const [rejected, setRejected] = useState<Record<string, string>>(() => Object.fromEntries(fields.map((field: ControlRecord) => [field.name, (sample.rejected_aliases?.[field.name] || []).join(', ')])))
  const [absent, setAbsent] = useState<string[]>(sample.absent_fields || [])
  const [busy, setBusy] = useState('')
  const [preview, setPreview] = useState<{ url: string; mediaType: string; filename: string } | null>(null)
  const objectUrl = useRef('')
  useEffect(() => () => { if (objectUrl.current) URL.revokeObjectURL(objectUrl.current) }, [])
  function aliases(value: string) { return value.split(',').map(item => item.trim()).filter(Boolean) }
  async function save() {
    const expectedFields = Object.fromEntries(fields.filter((field: ControlRecord) => !absent.includes(field.name) && expected[field.name] !== '').map((field: ControlRecord) => {
      const raw = expected[field.name]
      const value = ['number', 'integer'].includes(field.data_type) && raw !== '' ? Number(raw) : field.data_type === 'boolean' ? raw === 'true' : raw
      return [field.name, value]
    }))
    if (!Object.keys(expectedFields).length) { notify('Confirm at least one expected value or mark fields absent', 'error'); return }
    if (Object.values(expectedFields).some(value => typeof value === 'number' && !Number.isFinite(value))) { notify('Numeric expected values must be valid numbers', 'error'); return }
    const acceptedDecisions = fields.map((field: ControlRecord): [string, string[]] => [field.name, aliases(accepted[field.name] || '')]).filter((entry: [string, string[]]) => entry[1].length > 0)
    const rejectedDecisions = fields.map((field: ControlRecord): [string, string[]] => [field.name, aliases(rejected[field.name] || '')]).filter((entry: [string, string[]]) => entry[1].length > 0)
    const body = { expected_fields: expectedFields, accepted_aliases: Object.fromEntries(acceptedDecisions), rejected_aliases: Object.fromEntries(rejectedDecisions), absent_fields: absent, actor }
    setBusy('save')
    try { if (demo) notify('Demo annotations validated; no sample or policy changed'); else await run(`/documents/training/samples/${sample.sample_id}/annotate`, body, 'Expected values, aliases, and absent-field decisions saved') } finally { setBusy('') }
  }
  async function revision() {
    setBusy('revision')
    try { await run(`/documents/training/samples/${sample.sample_id}/revision`, { actor }, 'Draft client profile created; production remains unchanged until separate activation') } finally { setBusy('') }
  }
  async function openPreview() {
    if (!client || demo) return
    setBusy('preview')
    try {
      const result = await client.trainingContent(sample.sample_id)
      if (objectUrl.current) URL.revokeObjectURL(objectUrl.current)
      const url = URL.createObjectURL(result.blob); objectUrl.current = url
      setPreview({ url, mediaType: result.mediaType, filename: result.filename })
    } catch (error) { notify(error instanceof Error ? error.message : String(error), 'error') }
    finally { setBusy('') }
  }
  return <section className="control-panel training-annotation"><div className="section-heading"><div><p className="overline">{sample.split} / {sample.client_id}</p><h2>{sample.filename}</h2><p>{sample.document_id} · schema v{sample.schema_version} · profile v{sample.profile_version}</p></div><span className={`control-pill ${sample.status}`}>{sample.status}</span></div><div className="document-content-actions"><span><ShieldCheck size={15} />Offline extraction · no result event published</span><button className="secondary-button compact" disabled={demo || busy !== ''} onClick={() => void openPreview()}>{busy === 'preview' ? <LoaderCircle size={15} className="spin" /> : <Eye size={15} />}Inspect original</button></div>{preview && <div className="document-preview training-preview"><div><strong>{preview.filename}</strong><button className="icon-button" onClick={() => setPreview(null)} aria-label="Close training preview"><X size={16} /></button></div>{preview.mediaType.includes('pdf') ? <iframe src={preview.url} title={`Training sample ${sample.filename}`} /> : <p>This Word document cannot be rendered inline. Its extracted evidence remains available below.</p>}</div>}
    <div className="annotation-head"><div><h3>Reviewer-confirmed extraction contract</h3><p>Correct the expected value, accept useful source labels, reject misleading labels, or explicitly mark a field absent.</p></div><span>{fields.length} canonical fields</span></div><div className="annotation-table-head"><span>Field / evidence</span><span>Expected value</span><span>Accept aliases</span><span>Reject aliases</span><span>Absent</span></div>{fields.map((field: ControlRecord) => {
      const evidence = sample.field_evidence?.[field.name] || {}
      const source = evidence.evidence || {}
      return <div className="annotation-row" key={field.name}><div className="annotation-evidence"><code>{field.name}</code><span>{field.data_type}{field.required ? ' · required' : ''}</span><small>{source.source_label || 'No source label'} {source.page ? `· p.${source.page}` : ''}</small>{source.excerpt && <q>{source.excerpt}</q>}</div><input aria-label={`Expected ${field.name}`} value={expected[field.name] || ''} disabled={absent.includes(field.name)} onChange={event => setExpected(values => ({ ...values, [field.name]: event.target.value }))} /><input aria-label={`Accepted aliases for ${field.name}`} value={accepted[field.name] || ''} onChange={event => setAccepted(values => ({ ...values, [field.name]: event.target.value }))} placeholder="Confirm labels" /><input aria-label={`Rejected aliases for ${field.name}`} value={rejected[field.name] || ''} onChange={event => setRejected(values => ({ ...values, [field.name]: event.target.value }))} placeholder="Never map labels" /><label className="check-label"><input type="checkbox" checked={absent.includes(field.name)} onChange={event => setAbsent(values => event.target.checked ? [...values, field.name] : values.filter(item => item !== field.name))} />Absent</label></div>
    })}<div className="annotation-actions"><p><CircleAlert size={14} />Alias rejection is retained as reviewer evidence. It does not automatically alter production validation rules.</p><div className="row-actions"><button className="secondary-button" disabled={demo || busy !== ''} onClick={() => void save()}>{busy === 'save' ? <LoaderCircle size={16} className="spin" /> : <Save size={16} />}Save annotations</button><button className="primary-button" disabled={demo || busy !== '' || !Object.keys(sample.expected_fields || {}).length} title={!Object.keys(sample.expected_fields || {}).length ? 'Save annotations before generating a draft' : 'Create a governed client-profile draft'} onClick={() => void revision()}>{busy === 'revision' ? <LoaderCircle size={16} className="spin" /> : <BookOpenCheck size={16} />}Generate draft revision</button></div></div></section>
}

function EvaluationWorkspace({ data, demo, actor, run, notify }: Props) {
  const eligible = data.trainingSamples.filter(item => item.split === 'evaluation' && item.status === 'ready' && hasAnnotations(item))
  const [selected, setSelected] = useState<string[]>(eligible.map(item => item.sample_id))
  const first = eligible[0]
  const schemas = data.documentSchemas.filter(item => !first || item.schema_id === first.schema_id)
  const profiles = data.documentProfiles.filter(item => !first || item.profile_id === first.profile_id)
  const [schemaKey, setSchemaKey] = useState(first ? `${first.schema_id}:${first.schema_version}` : '')
  const [profileKey, setProfileKey] = useState(first ? `${first.profile_id}:${first.profile_version}` : '')
  const [name, setName] = useState('Held-out client document evaluation')
  const [baseline, setBaseline] = useState('')
  const [busy, setBusy] = useState(false)
  const latestEvaluation = data.documentEvaluations[0]
  async function evaluate(event: React.FormEvent) {
    event.preventDefault()
    if (!selected.length) { notify('Select at least one annotated held-out sample', 'error'); return }
    const [schemaId, schemaVersion] = schemaKey.split(':'), [profileId, profileVersion] = profileKey.split(':')
    setBusy(true)
    try { if (demo) notify('Demo evaluation selection validated; no extraction was run'); else await run('/documents/training/evaluations', { name, schema_id: schemaId, schema_version: Number(schemaVersion), profile_id: profileId, profile_version: Number(profileVersion), sample_ids: selected, baseline_evaluation_id: baseline, actor }, 'Held-out evaluation completed with per-field metrics') } finally { setBusy(false) }
  }
  return <><div className="evaluation-layout"><form className="control-panel form-stack evaluation-form" onSubmit={event => void evaluate(event)}><div className="section-heading"><div><p className="overline">HELD-OUT VALIDATION</p><h2>Evaluate a candidate policy</h2><p>Samples are reprocessed under the selected versions. Training samples cannot enter this scoring set.</p></div><FlaskConical size={22} /></div><label>Evaluation name<input required value={name} onChange={event => setName(event.target.value)} /></label><div className="form-grid"><label>Canonical schema<select required value={schemaKey} onChange={event => setSchemaKey(event.target.value)}>{schemas.map(item => <option key={`${item.schema_id}:${item.version}`} value={`${item.schema_id}:${item.version}`}>{item.schema_id} · v{item.version} · {item.status}</option>)}</select></label><label>Client profile<select required value={profileKey} onChange={event => setProfileKey(event.target.value)}>{profiles.map(item => <option key={`${item.profile_id}:${item.version}`} value={`${item.profile_id}:${item.version}`}>{item.profile_id} · v{item.version} · {item.status}</option>)}</select></label></div><fieldset className="evaluation-samples"><legend>Held-out samples · {selected.length}/{eligible.length} selected</legend>{eligible.map(item => <label className="check-label" key={item.sample_id}><input type="checkbox" checked={selected.includes(item.sample_id)} onChange={event => setSelected(values => event.target.checked ? [...values, item.sample_id] : values.filter(id => id !== item.sample_id))} /><span>{item.filename}<small>{item.client_id} · {Object.keys(item.expected_fields || {}).length} expected fields</small></span></label>)}{!eligible.length && <p>No annotated evaluation samples are available.</p>}</fieldset><label>Regression baseline<select value={baseline} onChange={event => setBaseline(event.target.value)}><option value="">No baseline comparison</option>{data.documentEvaluations.map(item => <option value={item.evaluation_id} key={item.evaluation_id}>{item.name} · {percent(item.field_accuracy)}</option>)}</select></label><button className="primary-button" disabled={demo || busy || !eligible.length}>{busy ? <LoaderCircle size={16} className="spin" /> : <FlaskConical size={16} />}Run held-out evaluation</button></form><section className="control-panel evaluation-results"><div className="section-heading"><div><h2>{latestEvaluation?.name || 'Evaluation results'}</h2><p>{latestEvaluation ? `${latestEvaluation.sample_count} samples · schema v${latestEvaluation.schema_version} · profile v${latestEvaluation.profile_version}` : 'Run an evaluation to compare field-level extraction quality.'}</p></div>{latestEvaluation && <span className={`control-pill ${latestEvaluation.regressions?.length ? 'warning' : 'completed'}`}>{latestEvaluation.regressions?.length ? `${latestEvaluation.regressions.length} regressions` : 'No regressions'}</span>}</div>{latestEvaluation ? <><div className="evaluation-metrics"><div><span>Field accuracy</span><strong>{percent(latestEvaluation.field_accuracy)}</strong></div><div><span>Exact documents</span><strong>{percent(latestEvaluation.exact_match_rate)}</strong></div><div><span>Required completion</span><strong>{percent(latestEvaluation.required_completion_rate)}</strong></div><div><span>Validation pass</span><strong>{percent(latestEvaluation.validation_pass_rate)}</strong></div><div><span>Human review</span><strong>{percent(latestEvaluation.human_review_rate)}</strong></div></div><div className="field-score-head"><span>Canonical field</span><span>Matched / expected</span><span>Accuracy</span></div>{(Object.entries(latestEvaluation.fields || {}) as [string, ControlRecord][]).map(([field, value]) => <div className="field-score-row" key={field}><code>{field}</code><span>{value.matched}/{value.expected}<small>{value.missing} missing · {value.incorrect} incorrect</small></span><div><strong>{percent(value.accuracy)}</strong><span className="score-track"><i style={{ width: `${Number(value.accuracy) * 100}%` }} /></span></div></div>)}{latestEvaluation.regressions?.length > 0 && <div className="evaluation-regressions"><CircleAlert size={17} /><div><strong>Accuracy regressions against baseline</strong>{latestEvaluation.regressions.map((item: string) => <p key={item}>{item}</p>)}</div></div>}</> : <Empty title="No evaluation baseline" detail="Annotate held-out samples and run the first candidate-policy evaluation." />}</section></div><section className="control-panel release-gate"><div className="section-heading"><div><h2>Separate activation gate</h2><p>Evaluation does not activate a draft. Review metrics, then use a different approver for the selected immutable profile version.</p></div><ShieldCheck size={21} /></div>{data.documentProfiles.filter(item => item.status === 'draft').map(profile => <div className="release-gate-row" key={`${profile.profile_id}:${profile.version}`}><div><code>{profile.profile_id} · v{profile.version}</code><span>{profile.client_id} / {profile.document_type} · {Object.keys(profile.aliases || {}).length} aliased fields · {profile.examples?.length || 0} examples</span></div><span>Creator {who(profile.created_by, '—')}</span><button className="primary-button compact" disabled={demo} onClick={() => void run(`/documents/profiles/${profile.profile_id}/activate`, { version: profile.version, actor }, `Profile ${profile.profile_id} v${profile.version} activated`)}><Check size={15} />Activate v{profile.version}</button></div>)}</section></>
}
