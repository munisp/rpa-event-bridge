import { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowLeft, Check, CircleAlert, KeyRound, LoaderCircle, Maximize2, Minimize2, Play, Square, Trash2, X } from 'lucide-react'
import type { BridgeClient } from '@/lib/bridge-api'

type CapturedStep = { index: number; step: Record<string, unknown>; describe: string; sensitive: boolean; page_url: string }
type Session = { session_id: string; platform: string; name: string; start_url: string; url: string; steps: CapturedStep[]; viewport: { width: number; height: number } }

const SPECIAL = new Set(['Enter', 'Tab', 'Backspace', 'Delete', 'Escape', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Home', 'End', 'PageUp', 'PageDown'])

/** Record a workflow by using a real browser that runs on the bridge, shown live here. */
export default function BrowserRecorder({ client, platforms, onClose }: { client: BridgeClient; platforms: string[]; onClose: () => void }) {
  const [platform, setPlatform] = useState('')
  const [platformTouched, setPlatformTouched] = useState(false)
  const [name, setName] = useState('')
  const [url, setUrl] = useState('https://')
  const [reuse, setReuse] = useState(true)
  const [session, setSession] = useState<Session | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [done, setDone] = useState<Record<string, any> | null>(null)

  function changeUrl(value: string) {
    setUrl(value)
    if (!platformTouched) setPlatform(appFromUrl(value))
  }
  const isNew = platform.length > 1 && !platforms.includes(platform)

  async function start(event: React.FormEvent) {
    event.preventDefault(); setError(''); setBusy(true)
    try { setSession(await client.post<Session>('/api/v1/recorder', { platform, name, url, reuse_session: reuse })) }
    catch (exc) { setError(exc instanceof Error ? exc.message : String(exc)) }
    finally { setBusy(false) }
  }

  if (done?.sign_in_only) return <Overlay title="Sign-in saved" onClose={onClose}>
    <div className="rec-done"><KeyRound size={28} /><h2>{String(done.platform)}</h2>
      <p>The signed-in session for <strong>{String(done.platform)}</strong> is kept on the bridge, readable only by it. New recordings and <strong>Run replay</strong> for this app start signed in. No password is stored: only the session the app gave the browser.</p>
      <p>If the app ends the session, a replay says so, and you sign in here once more.</p>
      <button className="primary-button" onClick={onClose}>Back to Workflows</button></div>
  </Overlay>

  if (done) return <Overlay title="Recording saved" onClose={onClose}>
    <div className="rec-done"><Check size={28} /><h2>{String(done.workflow?.platform)}/{String(done.workflow?.name)} v{String(done.workflow?.version)}</h2>
      <p>Saved as a <strong>draft</strong> in Workflows with {Array.isArray(done.workflow?.steps) ? done.workflow.steps.length : 0} steps.{done.session_state ? ' The signed-in browser session was kept for this app, so the robot can replay without signing in again.' : ''}{done.videos ? ' A video of the session is kept with it: open the workflow to watch it.' : ''}</p>
      <p>Next: open it in Workflows and use <strong>Run replay</strong> (it starts with the saved sign-in), then <strong>Approve</strong> and <strong>Activate</strong>.</p>
      <button className="primary-button" onClick={onClose}>Back to Workflows</button></div>
  </Overlay>

  if (!session) return <Overlay title="Record in browser" onClose={onClose}>
    <form className="rec-start" onSubmit={start}>
      <p>A browser opens on the bridge and is shown here. Use it as you normally would: every click, typed field and choice becomes a step. Password fields are never saved as text.</p>
      <label>Start address<input value={url} onChange={e => changeUrl(e.target.value)} type="url" pattern="https?://.+" placeholder="https://any-website.com" required /></label>
      <label>App<input value={platform} list="rec-apps" required pattern="[a-z][a-z0-9_]{1,63}" title="Lower-case letters, digits and _"
        onChange={e => { setPlatformTouched(true); setPlatform(e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, '_')) }} placeholder="filled in from the address" />
        <datalist id="rec-apps">{platforms.map(p => <option key={p} value={p} />)}</datalist>
        <small className="rec-hint">{isNew ? `New app: "${platform}" will be added to the bridge when you start.` : platform ? 'Existing app: its saved sign-in is reused.' : 'Any website works. Pick a name to group its workflows and sign-in.'}</small></label>
      <label>Workflow name<input value={name} onChange={e => setName(e.target.value)} pattern="[a-zA-Z0-9_-]+" placeholder="e.g. open_emails" required /></label>
      <label className="check-label"><input type="checkbox" checked={reuse} onChange={e => setReuse(e.target.checked)} />Start signed in, if a session was kept for this app</label>
      {error && <p className="form-error"><CircleAlert size={15} />{error}</p>}
      <div className="modal-actions"><button type="button" className="secondary-button" onClick={onClose}>Cancel</button><button className="primary-button" disabled={busy}>{busy ? <LoaderCircle className="spin" size={16} /> : <Play size={16} />}Open browser</button></div>
    </form>
  </Overlay>

  return <LiveRecorder client={client} initial={session} onSaved={setDone} onClose={onClose} />
}

function LiveRecorder({ client, initial, onSaved, onClose }: { client: BridgeClient; initial: Session; onSaved: (r: Record<string, any>) => void; onClose: () => void }) {
  const [steps, setSteps] = useState<CapturedStep[]>(initial.steps)
  const [address, setAddress] = useState(initial.url || initial.start_url)
  const [status, setStatus] = useState<'connecting' | 'live' | 'ended'>('connecting')
  const [notice, setNotice] = useState('')
  const [secrets, setSecrets] = useState<Record<number, string>>({})
  const [saving, setSaving] = useState(false)
  const [wide, setWide] = useState(false)
  const ws = useRef<WebSocket | null>(null)
  const img = useRef<HTMLImageElement | null>(null)
  const lastMove = useRef(0)
  const id = initial.session_id
  const vp = initial.viewport

  useEffect(() => {
    const socket = new WebSocket(client.wsUrl(`/api/v1/recorder/${id}/live`))
    ws.current = socket
    socket.onopen = () => socket.send(JSON.stringify({ type: 'hello', ...client.wsHello() }))
    socket.onmessage = (event) => {
      const msg = JSON.parse(event.data)
      if (msg.type === 'frame' && img.current) img.current.src = `data:image/jpeg;base64,${msg.data}`
      else if (msg.type === 'ready') { setStatus('live'); setSteps(msg.steps) }
      else if (msg.type === 'steps') setSteps(msg.steps)
      else if (msg.type === 'url') setAddress(msg.url)
      else if (msg.type === 'notice') setNotice(msg.detail)
      else if (msg.type === 'error') { setNotice(msg.detail); setStatus('ended') }
      else if (msg.type === 'closed') setStatus('ended')
    }
    socket.onclose = () => setStatus(s => s === 'live' ? 'ended' : s)
    return () => socket.close()
  }, [client, id])

  const send = useCallback((msg: Record<string, unknown>) => {
    if (ws.current?.readyState === WebSocket.OPEN) ws.current.send(JSON.stringify(msg))
  }, [])
  const point = (event: React.MouseEvent) => {
    const rect = event.currentTarget.getBoundingClientRect()
    return { x: (event.clientX - rect.left) * vp.width / rect.width, y: (event.clientY - rect.top) * vp.height / rect.height }
  }
  const button = (event: React.MouseEvent) => event.button === 2 ? 'right' : event.button === 1 ? 'middle' : 'left'

  function onKeyDown(event: React.KeyboardEvent) {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'v') return   // handled by onPaste
    const mods = [event.shiftKey && 'Shift', event.ctrlKey && 'Control', event.altKey && 'Alt', event.metaKey && 'Meta'].filter(Boolean)
    if (event.key.length === 1 && !event.ctrlKey && !event.metaKey) send({ type: 'text', text: event.key })
    else if (SPECIAL.has(event.key)) send({ type: 'key', key: event.key, modifiers: mods.filter(m => m !== 'Shift') })
    else if ((event.ctrlKey || event.metaKey) && event.key.length === 1) send({ type: 'key', key: event.key, modifiers: mods })
    else return
    event.preventDefault()
  }

  async function removeStep(index: number) {
    try { const s = await client.request<Session>(`/api/v1/recorder/${id}/steps/${index}`, { method: 'DELETE' }); setSteps(s.steps) }
    catch (exc) { setNotice(exc instanceof Error ? exc.message : String(exc)) }
  }
  async function save() {
    setSaving(true); setNotice('')
    try {
      const sensitive_env: Record<number, string> = {}
      for (const s of steps) if (s.sensitive) sensitive_env[s.index] = (secrets[s.index] || '').trim()
      onSaved(await client.post(`/api/v1/recorder/${id}/stop`, { sensitive_env, save_session: true }))
    } catch (exc) { setNotice(exc instanceof Error ? exc.message : String(exc)) }
    finally { setSaving(false) }
  }
  async function saveSignIn() {
    setSaving(true); setNotice('')
    try { onSaved(await client.post(`/api/v1/recorder/${id}/stop`, { sign_in_only: true })) }
    catch (exc) { setNotice(exc instanceof Error ? exc.message : String(exc)) }
    finally { setSaving(false) }
  }
  async function cancel() {
    try { await client.post(`/api/v1/recorder/${id}/cancel`, {}) } catch { /* already gone */ }
    onClose()
  }
  const defaultSecret = `${initial.platform.toUpperCase().replace(/[^A-Z0-9]/g, '_')}_PASSWORD`

  return <div className="rec-overlay" role="dialog" aria-modal="true" aria-label="Recording in browser">
    <header className="rec-bar">
      <span className={`rec-dot ${status}`} aria-hidden="true" /><strong>{status === 'live' ? 'Recording' : status === 'connecting' ? 'Connecting…' : 'Browser closed'}</strong>
      <code className="rec-name">{initial.platform}/{initial.name}</code>
      <button className="icon-button" onClick={() => send({ type: 'back' })} aria-label="Back" title="Back"><ArrowLeft size={17} /></button>
      <form className="rec-address" onSubmit={e => { e.preventDefault(); send({ type: 'navigate', url: address }) }}><input value={address} onChange={e => setAddress(e.target.value)} aria-label="Address" /></form>
      <button className="icon-button" onClick={() => setWide(w => !w)} aria-label={wide ? 'Show steps' : 'Full width'} title={wide ? 'Show steps' : 'Full width (hide steps)'}>{wide ? <Minimize2 size={17} /> : <Maximize2 size={17} />}</button>
      <button className="secondary-button compact" onClick={() => void cancel()}><X size={16} />Discard</button>
      <button className="secondary-button compact" onClick={() => void saveSignIn()} disabled={saving || status === 'connecting'} title="Keep only the signed-in session for this app; no workflow is saved"><KeyRound size={15} />Save sign-in only</button>
      <button className="primary-button compact" onClick={() => void save()} disabled={saving || status === 'connecting'}>{saving ? <LoaderCircle className="spin" size={16} /> : <Square size={14} />}Stop &amp; save</button>
    </header>
    {notice && <p className="rec-notice"><CircleAlert size={15} />{notice}</p>}
    <div className={`rec-body${wide ? ' wide' : ''}`}>
      <div className="rec-screen" tabIndex={0} onKeyDown={onKeyDown}
        onPaste={e => { const t = e.clipboardData.getData('text'); if (t) send({ type: 'text', text: t }); e.preventDefault() }}
        onContextMenu={e => e.preventDefault()}>
        <img ref={img} alt="Live browser" draggable={false} style={{ aspectRatio: `${vp.width} / ${vp.height}` }}
          onMouseDown={e => { (e.currentTarget.parentElement as HTMLElement).focus(); send({ type: 'mouse', event: 'down', button: button(e), ...point(e) }); e.preventDefault() }}
          onMouseUp={e => send({ type: 'mouse', event: 'up', button: button(e), ...point(e) })}
          onMouseMove={e => { const now = Date.now(); if (now - lastMove.current > 50) { lastMove.current = now; send({ type: 'mouse', event: 'move', ...point(e) }) } }}
          onWheel={e => send({ type: 'wheel', dx: e.deltaX, dy: e.deltaY })} />
        {status !== 'live' && <div className="rec-veil">{status === 'connecting' ? <LoaderCircle className="spin" size={28} /> : 'The recording browser has closed.'}</div>}
      </div>
      <aside className="rec-steps">
        <h3>Steps <span>{steps.length}</span></h3>
        <p>Click inside the browser, then type. Each action appears here.</p>
        <ol>{steps.map(s => <li key={`${s.index}-${s.describe}`}>
          <div><code>{String(s.step.action)}</code><span>{s.describe || String(s.step.url || s.step.selector || '')}</span>
            {s.index > 0 && <button className="icon-button" onClick={() => void removeStep(s.index)} aria-label={`Remove step ${s.index + 1}`}><Trash2 size={14} /></button>}</div>
          {s.step.value !== undefined && !s.sensitive && <small>value: {String(s.step.value)}</small>}
          {s.sensitive && <label className="rec-secret"><KeyRound size={13} />Secret name<input value={secrets[s.index] ?? ''} placeholder={defaultSecret}
            onChange={e => setSecrets({ ...secrets, [s.index]: e.target.value.toUpperCase().replace(/[^A-Z0-9_]/g, '_') })} onFocus={e => { if (!e.target.value) setSecrets({ ...secrets, [s.index]: defaultSecret }) }} /></label>}
        </li>)}</ol>
      </aside>
    </div>
  </div>
}

/** "https://app.hubspot.com/x" -> "hubspot", "https://www.resend.com" -> "resend", "http://rpa-redmine:3000" -> "rpa_redmine". */
export function appFromUrl(value: string): string {
  let host = ''
  try { host = new URL(value).hostname.toLowerCase() } catch { return '' }
  if (!host || /^[0-9.]+$/.test(host)) return ''
  const parts = host.split('.').filter(p => !['www', 'app', 'apps', 'dashboard', 'portal', 'my', 'web', 'login', 'auth', 'console', 'admin'].includes(p))
  const twoPartTld = parts.length >= 3 && ['co', 'com', 'org', 'net', 'gov', 'ac', 'edu'].includes(parts[parts.length - 2])
  const main = parts.length === 1 ? parts[0] : parts[parts.length - (twoPartTld ? 3 : 2)] || parts[0]
  const name = (main || '').replace(/[^a-z0-9_]/g, '_').replace(/^[^a-z]+/, '').slice(0, 64)
  return name.length > 1 ? name : ''
}

function Overlay({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return <div className="modal-backdrop"><section className="modal" role="dialog" aria-modal="true" aria-label={title}>
    <div className="modal-heading"><h2>{title}</h2><button className="icon-button" onClick={onClose} aria-label="Close dialog"><X size={20} /></button></div>{children}</section></div>
}
