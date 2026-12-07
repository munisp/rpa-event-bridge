"""In-console browser recorder.

A person records a workflow by using a real browser that runs on the bridge and is shown live in the console:
Chromium's screencast frames go to the console over a WebSocket, and the person's mouse and keyboard come back
the same way. A script inside the recorded page turns each click, typed field and choice into a BrowserStep
(semantic locator first, CSS fallbacks after). On save the steps go through the normal recording service, so
drafts, replay validation, approval and the sensitive-value guard all apply unchanged, and the signed-in browser
state is kept for the platform so the robot can replay without a separate sign-in.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import logging
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import json
import os

from .config import BrowserStep, CircuitBreakerConfig, PlatformConfig

log = logging.getLogger(__name__)

VIEWPORT = {"width": 1280, "height": 800}
MAX_SESSIONS = 2
IDLE_SECONDS = 15 * 60
SESSION_DIR = Path("artifacts") / "recordings"
# Live view: draw at 2x so text stays sharp on high-density screens; JPEG quality high enough for small text.
SCALE = 2
FRAME_QUALITY = 85
# Each recording is also filmed; the video is kept with the saved workflow (newest MAX_VIDEOS kept).
VIDEO_DIR = SESSION_DIR / "videos"
VIDEO_TMP = Path("/tmp/rpa-recorder-video")
VIDEO_SIZE = {"width": 1600, "height": 1000}
MAX_VIDEOS = 50
_WORKFLOW_ID = re.compile(r"^[0-9a-f-]{32,36}$")
# Apps first recorded in the console (not in the config file) are kept here and loaded at start-up.
PLATFORMS_FILE = SESSION_DIR / "platforms.json"
APP_NAME = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


def new_platform_config() -> PlatformConfig:
    """Gentle defaults for an app added from the console: check once a minute, one browser, back off after 3 failures."""
    return PlatformConfig(
        poll_interval_seconds=60, adaptive_polling=True, max_poll_interval_seconds=300, polling_jitter_seconds=5,
        max_concurrency=1, metadata={"added_by": "console recorder"},
        circuit_breaker=CircuitBreakerConfig(enabled=True, failure_threshold=3, recovery_timeout_seconds=300),
    )


def load_saved_platforms(config: Any, path: Path = PLATFORMS_FILE) -> list[str]:
    """Add apps saved by the recorder to config.platforms (in place, so every holder of the dict sees them).
    An app named in the config file keeps its own settings, unless it is only an implicit default."""
    try:
        saved = json.loads(path.read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        log.warning("Could not read %s: %s", path, exc)
        return []
    added = []
    for name, raw in saved.items():
        if not APP_NAME.match(name):
            continue
        current = config.platforms.get(name)
        if current is None or current == PlatformConfig():
            try:
                config.platforms[name] = PlatformConfig(**raw)
                added.append(name)
            except Exception as exc:  # noqa: BLE001 - a bad entry must not stop the bridge
                log.warning("Skipping saved app %s: %s", name, exc)
    return added


def ensure_platform(config: Any, name: str, path: Path = PLATFORMS_FILE) -> bool:
    """Make sure `name` is a usable app; create and save it if new. Returns True when it was created."""
    if not APP_NAME.match(name):
        raise HTTPException(status_code=422, detail="App names use lower-case letters, digits and _ (start with a letter)")
    current = config.platforms.get(name)
    if current is not None:
        if not current.enabled:
            raise HTTPException(status_code=409, detail=f"App {name} is switched off in the bridge settings")
        return False
    platform = new_platform_config()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        saved = {}
    saved[name] = platform.model_dump(mode="json")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(saved, indent=2, sort_keys=True))
    os.replace(tmp, path)
    config.platforms[name] = platform
    return True
_SENSITIVE_HINT = re.compile(r"pass(word)?|secret|token|api[\s_-]?key|otp|one[_-]?time|pin\b|cvv|card", re.I)
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]{0,127}$")
_KEYS = {
    "Enter", "Tab", "Backspace", "Delete", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
    "Home", "End", "PageUp", "PageDown", "Space",
}

# Runs inside every recorded page. It never sends a password field's value: such fields are reported as
# sensitive and the value stays in the browser.
CAPTURE_SCRIPT = r"""
(() => {
  if (window.__rpaRecorderInstalled) return; window.__rpaRecorderInstalled = true;
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const short = s => { s = clean(s); return s.length > 80 ? '' : s; };
  const esc = s => (window.CSS && CSS.escape) ? CSS.escape(s) : s.replace(/[^a-zA-Z0-9_-]/g, '\\$&');
  const dynamicId = id => /\d{3,}|[0-9a-f]{8}-|:r\d|^ember|^react|^mui-/i.test(id);
  const roleOf = el => {
    const r = el.getAttribute('role'); if (r) return r;
    const t = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
    if (t === 'a' && el.hasAttribute('href')) return 'link';
    if (t === 'button' || (t === 'input' && ['submit', 'button', 'reset'].includes(type))) return 'button';
    if (t === 'input' && type === 'checkbox') return 'checkbox';
    if (t === 'input' && type === 'radio') return 'radio';
    if (t === 'select') return 'combobox';
    if (t === 'textarea' || (t === 'input' && !['hidden', 'file', 'image'].includes(type))) return 'textbox';
    if (/^h[1-6]$/.test(t)) return 'heading';
    return null;
  };
  const labelOf = el => {
    const aria = el.getAttribute('aria-label'); if (aria) return short(aria);
    const by = el.getAttribute('aria-labelledby');
    if (by) { const l = by.split(/\s+/).map(i => document.getElementById(i)).filter(Boolean).map(n => n.innerText).join(' '); if (short(l)) return short(l); }
    if (el.id) { const l = document.querySelector(`label[for="${esc(el.id)}"]`); if (l && short(l.innerText)) return short(l.innerText); }
    const wrap = el.closest('label'); if (wrap && short(wrap.innerText)) return short(wrap.innerText);
    return '';
  };
  const nameOf = el => short(el.getAttribute('aria-label') || el.innerText || el.value || el.getAttribute('title') || el.getAttribute('alt') || '');
  const cssPath = el => {
    if (el.id && !dynamicId(el.id)) return '#' + esc(el.id);
    for (const a of ['data-testid', 'data-test', 'data-qa', 'name']) {
      const v = el.getAttribute(a); if (v) return `${el.tagName.toLowerCase()}[${a}="${v.replace(/"/g, '\\"')}"]`;
    }
    const parts = []; let n = el;
    while (n && n.nodeType === 1 && parts.length < 5 && n !== document.body) {
      let p = n.tagName.toLowerCase();
      if (n.id && !dynamicId(n.id)) { parts.unshift('#' + esc(n.id)); break; }
      const sib = n.parentElement ? [...n.parentElement.children].filter(c => c.tagName === n.tagName) : [];
      if (sib.length > 1) p += `:nth-of-type(${sib.indexOf(n) + 1})`;
      parts.unshift(p); n = n.parentElement;
    }
    return parts.join(' > ');
  };
  const describe = el => {
    const out = { candidates: [] };
    const tid = el.getAttribute('data-testid');
    const role = roleOf(el), label = labelOf(el), ph = el.getAttribute('placeholder');
    const href = el.tagName === 'A' ? el.getAttribute('href') : null;
    if (tid) out.test_id = tid;
    else if (role === 'textbox' || role === 'combobox' || role === 'checkbox' || role === 'radio') {
      if (label) out.label = label; else if (ph) out.placeholder = short(ph);
      else if (role && nameOf(el) && role !== 'textbox') { out.role = role; out.name = nameOf(el); }
    } else if (role && nameOf(el)) { out.role = role; out.name = nameOf(el); }
    else if (label) out.label = label;
    const css = cssPath(el); if (css) out.candidates.push(css);
    if (href && !/^javascript:/i.test(href)) out.candidates.unshift(`a[href="${href.replace(/"/g, '\\"')}"]`);
    if (!out.test_id && !out.label && !out.placeholder && !out.role) { out.selector = out.candidates.shift() || el.tagName.toLowerCase(); }
    out.sensitive = (el.type || '').toLowerCase() === 'password' || el.autocomplete === 'one-time-code';
    out.hint = clean([label, ph, el.name, el.id, el.autocomplete].join(' '));
    out.describe = clean(`${role || el.tagName.toLowerCase()} ${label || nameOf(el) || ph || ''}`).slice(0, 100);
    return out;
  };
  const target = e => {
    let el = e.composedPath ? e.composedPath()[0] : e.target;
    if (el && el.nodeType !== 1) el = el.parentElement;
    const actionable = el && el.closest('a,button,input,select,textarea,label,summary,[role=button],[role=link],[role=menuitem],[role=tab],[role=option],[role=checkbox],[onclick]');
    return actionable || el;
  };
  const send = msg => { try { window.__rpaRecord(msg); } catch (_) {} };
  // A link to a PDF (or a click on an embedded PDF viewer) is recorded as "save the document", not as a click
  const PDF_URL = /\.pdf([?#]|$)|\/attachments\/download\//i;
  const documentOf = el => {
    const a = el.closest('a[href]');
    // e.g. Redmine shows "INV-3107.pdf" linking to /attachments/1 (a view page that links the file)
    if (a && (PDF_URL.test(a.getAttribute('href')) || /\.pdf$/i.test(clean(a.innerText)) || a.hasAttribute('download') || (a.getAttribute('type') || '').toLowerCase() === 'application/pdf')) return { el: a, url: a.href, file: /\.pdf$/i.test(clean(a.innerText)) ? clean(a.innerText) : '' };
    const v = el.closest('embed,iframe,object');
    const src = v && (v.getAttribute('src') || v.getAttribute('data') || '');
    if (v && (PDF_URL.test(src) || (v.getAttribute('type') || '').toLowerCase() === 'application/pdf')) return { el: v, url: new URL(src, location.href).href };
    return null;
  };
  const fileName = url => { try { return decodeURIComponent(new URL(url).pathname.split('/').pop() || 'document.pdf'); } catch (_) { return 'document.pdf'; } };
  document.addEventListener('click', e => {
    // B11: Enter in a form makes the browser "click" its submit button; that click has no pointer behind it
    if (e.detail === 0 && e.clientX === 0 && e.clientY === 0) return;
    const el = target(e); if (!el) return;
    const doc = documentOf(el);
    if (doc) {
      const d = describe(doc.el);
      send({ action: 'save_document', url: doc.url, ...d, describe: `save PDF ${doc.file || fileName(doc.url)}`.slice(0, 100) });
      return;
    }
    const t = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
    if ((t === 'input' && !['submit', 'button', 'reset', 'checkbox', 'radio', 'image'].includes(type)) || t === 'textarea' || t === 'select') return;
    send({ action: 'click', ...describe(el) });
  }, true);
  document.addEventListener('change', e => {
    const el = e.target; if (!el || el.nodeType !== 1) return;
    const t = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
    if (t === 'select') { send({ action: 'select_option', value: el.value, ...describe(el) }); return; }
    if (t === 'textarea' || (t === 'input' && !['checkbox', 'radio', 'submit', 'button', 'file', 'hidden'].includes(type))) {
      const d = describe(el);
      send({ action: 'fill', value: d.sensitive ? '' : el.value, ...d });
    }
  }, true);
  document.addEventListener('keydown', e => {
    if (e.key !== 'Enter') return;
    const el = e.target; if (!el || !['INPUT', 'TEXTAREA'].includes(el.tagName)) return;
    const d = describe(el);
    send({ action: 'fill', value: d.sensitive ? '' : el.value, ...d });
    send({ action: 'press', value: 'Enter', ...d });
  }, true);
})();
"""


class RecorderStartRequest(BaseModel):
    platform: str = Field(min_length=2, max_length=64)   # checked by ensure_platform (clear message)
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=100)
    url: str = Field(pattern=r"^https?://", max_length=2000)
    reuse_session: bool = True


class ReplayStartRequest(BaseModel):
    workflow_id: str = Field(pattern=r"^[0-9a-f-]{32,36}$")


class RecorderStopRequest(BaseModel):
    # step index -> environment variable name holding the real value (for password-like fields)
    sensitive_env: dict[int, str] = Field(default_factory=dict)
    removed: list[int] = Field(default_factory=list)
    save_session: bool = True
    # keep only the signed-in session (cookies and site storage, never the password); no workflow is created
    sign_in_only: bool = False


@dataclass
class CapturedStep:
    step: BrowserStep
    describe: str
    sensitive: bool = False
    page_url: str = ""

    def public(self, index: int) -> dict[str, Any]:
        data = self.step.model_dump(exclude_none=True, exclude_defaults=True)
        data["action"] = self.step.action
        if self.sensitive:
            data["value"] = "(hidden: choose a secret name)"
        return {"index": index, "step": data, "describe": self.describe, "sensitive": self.sensitive, "page_url": self.page_url}


@dataclass
class RecorderSession:
    session_id: str
    platform: str
    name: str
    actor: str
    start_url: str
    steps: list[CapturedStep] = field(default_factory=list)
    last_activity: float = field(default_factory=time.time)
    subscribers: set[WebSocket] = field(default_factory=set)
    playwright: Any = None
    browser: Any = None
    context: Any = None
    page: Any = None
    cdp: Any = None
    closed: bool = False
    video_pages: list[Any] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id, "platform": self.platform, "name": self.name,
            "start_url": self.start_url, "url": getattr(self.page, "url", ""),
            "steps": [s.public(i) for i, s in enumerate(self.steps)],
            "viewport": VIEWPORT, "idle_seconds_left": max(0, int(IDLE_SECONDS - (time.time() - self.last_activity))),
        }


def step_from_capture(raw: dict[str, Any]) -> tuple[BrowserStep, bool, str]:
    """Turn a capture-script message into a BrowserStep. Values of sensitive fields are never kept."""
    action = raw.get("action")
    if action not in {"click", "fill", "press", "select_option", "save_document"}:
        raise ValueError("unsupported captured action")
    hints = " ".join(str(raw.get(k) or "") for k in ("hint", "label", "name", "placeholder", "test_id"))
    sensitive = bool(raw.get("sensitive")) or (action == "fill" and bool(_SENSITIVE_HINT.search(hints)))
    data: dict[str, Any] = {"action": action}
    for key in ("test_id", "label", "placeholder", "selector"):
        if raw.get(key):
            data[key] = str(raw[key])[:500]
            break
    else:
        if raw.get("role"):
            data["role"] = str(raw["role"])[:50]
            if raw.get("name"):
                data["name"] = str(raw["name"])[:200]
    candidates = [str(c)[:500] for c in raw.get("candidates", []) if c][:5]
    if candidates:
        data["selector_candidates"] = candidates
    if action in {"fill", "select_option", "press"}:
        data["value"] = "" if (sensitive and action == "fill") else str(raw.get("value", ""))[:2000]
    if action == "save_document":
        sensitive = False
        if re.match(r"^https?://", str(raw.get("url") or "")):
            data["url"] = str(raw["url"])[:2000]
        if raw.get("value"):
            data["value"] = str(raw["value"])[:200]
        if not any(k in data for k in ("test_id", "label", "placeholder", "selector", "role", "url")) and not candidates:
            raise ValueError("captured document has no locator")
        if not any(k in data for k in ("test_id", "label", "placeholder", "selector", "role")) and candidates:
            data["selector"] = candidates[0]
            data["selector_candidates"] = candidates[1:]
        return BrowserStep(**data), False, str(raw.get("describe", ""))[:120]
    if not any(k in data for k in ("test_id", "label", "placeholder", "selector", "role")):
        if not candidates:
            raise ValueError("captured element has no locator")
        data["selector"] = data.pop("selector_candidates")[0]
    return BrowserStep(**data), sensitive and action == "fill", str(raw.get("describe", ""))[:120]


def _same_target(a: BrowserStep, b: BrowserStep) -> bool:
    keys = ("selector", "role", "name", "label", "text", "test_id", "placeholder")
    return all(getattr(a, k) == getattr(b, k) for k in keys)


def add_captured(steps: list[CapturedStep], new: CapturedStep) -> None:
    """Append, merging noise: repeated fills of one field keep the last value; a fill+press pair from the
    Enter key does not duplicate an identical earlier fill."""
    if steps and new.step.action == "fill":
        last = steps[-1]
        if last.step.action == "fill" and _same_target(last.step, new.step):
            steps[-1] = new
            return
        # B11: after fill + Enter the field reports a change again with the same value: not a new step
        if (len(steps) >= 2 and last.step.action == "press" and _same_target(last.step, new.step)
                and steps[-2].step.action == "fill" and _same_target(steps[-2].step, new.step)
                and steps[-2].step.value == new.step.value):
            return
    if steps and new.step.action == "press" and len(steps) >= 2:
        prev = steps[-1]
        if prev.step.action == "press" and _same_target(prev.step, new.step) and prev.step.value == new.step.value:
            return
    steps.append(new)


def default_document_source(config: Any) -> str:
    """The first document-intelligence intake (e.g. the supplier invoice inbox) with its defaults, as the
    save_document step's value: "supplier_invoices?client_id=...&document_type=invoice"; "" when there is none."""
    from urllib.parse import urlencode
    documents = getattr(config, "documents", None)
    triggers = list(getattr(documents, "triggers", []) or []) if documents and documents.enabled else []
    if not triggers:
        return ""
    defaults = dict(getattr(triggers[0], "defaults", {}) or {})
    return str(triggers[0].source) + (f"?{urlencode(defaults)}" if defaults else "")


def document_target(value: str, triggers: list[Any]) -> tuple[str, Any, dict[str, str]]:
    """Split a save_document value into (source, its trigger, hints); the trigger's defaults fill missing hints."""
    from urllib.parse import parse_qsl
    from .config import DOCUMENT_HINT_KEYS
    source, _, query = (value or "").strip().partition("?")
    trigger = next((t for t in triggers if t.source == source), None)
    hints = {k: v for k, v in (getattr(trigger, "defaults", {}) or {}).items() if k in DOCUMENT_HINT_KEYS}
    hints.update({k: v[:200] for k, v in parse_qsl(query) if k in DOCUMENT_HINT_KEYS and v})
    return source, trigger, hints


REPLAY_DIR = VIDEO_DIR / "replays"
MAX_REPLAYS = 50
_SIGNED_OUT_JS = "() => !!document.querySelector('input[type=password]:not([hidden])')"


@dataclass
class ReplayRun:
    """One robot run of a saved workflow in a fresh browser that starts with the app's saved sign-in."""
    run_id: str
    workflow_id: str
    platform: str
    name: str
    version: int
    actor: str
    session_used: bool
    status: str = "running"            # running | passed | failed | signed_out
    detail: str = ""
    step: int = 0
    steps_total: int = 0
    current: str = ""
    documents: list[dict[str, Any]] = field(default_factory=list)
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    video: bool = False
    evidence_recorded: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id, "workflow_id": self.workflow_id, "platform": self.platform, "name": self.name,
            "version": self.version, "actor": self.actor, "session_used": self.session_used, "status": self.status,
            "detail": self.detail, "step": self.step, "steps_total": self.steps_total, "current": self.current,
            "documents": self.documents, "started_at": self.started_at, "finished_at": self.finished_at,
            "video": self.video, "evidence_recorded": self.evidence_recorded,
        }


class RecorderManager:
    def __init__(self, runtime: Any, workflows: Any):
        self.runtime = runtime
        self.workflows = workflows
        self.sessions: dict[str, RecorderSession] = {}
        self._reaper: asyncio.Task | None = None
        self.replays: dict[str, ReplayRun] = {}
        self._replay_tasks: set[asyncio.Task] = set()

    def session_path(self, platform: str) -> Path:
        return SESSION_DIR / f"{platform}-session.json"

    def get(self, session_id: str) -> RecorderSession:
        session = self.sessions.get(session_id)
        if session is None or session.closed:
            raise HTTPException(status_code=404, detail="Unknown or finished recording")
        return session

    async def start(self, body: RecorderStartRequest, actor: str) -> RecorderSession:
        if ensure_platform(self.runtime.config, body.platform):
            log.info("New app %s added from the console recorder by %s", body.platform, actor)
            with contextlib.suppress(Exception):
                await self.runtime.store.audit("platform", body.platform, "added_in_console", {"actor": actor})
        live = [s for s in self.sessions.values() if not s.closed]
        if len(live) >= MAX_SESSIONS:
            raise HTTPException(status_code=429, detail="Too many recordings are open; stop one first")
        from playwright.async_api import async_playwright
        session = RecorderSession(uuid.uuid4().hex, body.platform, body.name, actor, body.url)
        try:
            session.playwright = await async_playwright().start()
            session.browser = await session.playwright.chromium.launch(headless=True)
            state = self.session_path(body.platform)
            session.context = await session.browser.new_context(
                viewport=VIEWPORT, device_scale_factor=SCALE,
                storage_state=str(state) if body.reuse_session and state.exists() else None,
                record_video_dir=str(VIDEO_TMP / session.session_id), record_video_size=VIDEO_SIZE,
            )
            await session.context.expose_binding("__rpaRecord", lambda source, msg: self._captured(session, source, msg))
            await session.context.add_init_script(CAPTURE_SCRIPT)
            session.context.on("page", lambda page: asyncio.ensure_future(self._follow(session, page)))
            page = await session.context.new_page()
            await self._follow(session, page)
            await page.goto(body.url, wait_until="domcontentloaded", timeout=45000)
            session.steps.append(CapturedStep(BrowserStep(action="goto", url=body.url), f"open {body.url}", page_url=body.url))
        except HTTPException:
            raise
        except Exception as exc:
            await self._close(session)
            raise HTTPException(status_code=502, detail=f"Could not open the recording browser: {exc.__class__.__name__}") from exc
        self.sessions[session.session_id] = session
        if self._reaper is None or self._reaper.done():
            self._reaper = asyncio.create_task(self._reap())
        return session

    async def _follow(self, session: RecorderSession, page: Any) -> None:
        """Show the newest page (a link that opens a new tab moves the view there)."""
        if session.closed:
            return
        if session.cdp is not None:
            with contextlib.suppress(Exception):
                await session.cdp.send("Page.stopScreencast")
        session.page = page
        if page not in session.video_pages:
            session.video_pages.append(page)
        page.on("close", lambda _: asyncio.ensure_future(self._page_closed(session, page)))
        page.on("framenavigated", lambda frame: asyncio.ensure_future(self._broadcast(session, {"type": "url", "url": page.url})) if frame == page.main_frame else None)
        session.cdp = await session.context.new_cdp_session(page)
        session.cdp.on("Page.screencastFrame", lambda params: asyncio.ensure_future(self._frame(session, params)))
        await session.cdp.send("Page.startScreencast", {
            "format": "jpeg", "quality": FRAME_QUALITY, "maxWidth": VIEWPORT["width"] * SCALE,
            "maxHeight": VIEWPORT["height"] * SCALE, "everyNthFrame": 1,
        })

    async def _page_closed(self, session: RecorderSession, page: Any) -> None:
        if session.page is page and not session.closed:
            remaining = [p for p in session.context.pages if not p.is_closed()]
            if remaining:
                await self._follow(session, remaining[-1])

    async def _frame(self, session: RecorderSession, params: dict[str, Any]) -> None:
        with contextlib.suppress(Exception):
            await session.cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]})
        await self._broadcast(session, {"type": "frame", "data": params["data"]})

    def _captured(self, session: RecorderSession, source: Any, msg: Any) -> None:
        if session.closed or not isinstance(msg, dict):
            return
        try:
            if msg.get("action") == "save_document" and not msg.get("value"):
                msg = {**msg, "value": default_document_source(self.runtime.config)}
            step, sensitive, describe = step_from_capture(msg)
        except Exception:
            return
        page = source.get("page") if isinstance(source, dict) else None
        page_url = getattr(page, "url", "") or ""
        add_captured(session.steps, CapturedStep(step, describe, sensitive, page_url))
        session.last_activity = time.time()
        asyncio.ensure_future(self._broadcast(session, {"type": "steps", "steps": [s.public(i) for i, s in enumerate(session.steps)]}))

    async def _broadcast(self, session: RecorderSession, message: dict[str, Any]) -> None:
        for ws in list(session.subscribers):
            try:
                await ws.send_json(message)
            except Exception:
                session.subscribers.discard(ws)

    async def handle_input(self, session: RecorderSession, msg: dict[str, Any]) -> None:
        page = session.page
        if page is None or page.is_closed():
            return
        session.last_activity = time.time()
        kind = msg.get("type")
        if kind == "mouse":
            x = max(0.0, min(float(msg.get("x", 0)), VIEWPORT["width"]))
            y = max(0.0, min(float(msg.get("y", 0)), VIEWPORT["height"]))
            button = msg.get("button", "left") if msg.get("button") in {"left", "right", "middle"} else "left"
            if msg.get("event") == "move":
                await page.mouse.move(x, y)
            elif msg.get("event") == "down":
                await page.mouse.move(x, y); await page.mouse.down(button=button)
            elif msg.get("event") == "up":
                await page.mouse.move(x, y); await page.mouse.up(button=button)
        elif kind == "wheel":
            await page.mouse.wheel(float(msg.get("dx", 0)), float(msg.get("dy", 0)))
        elif kind == "text":
            text = str(msg.get("text", ""))[:2000]
            if text:
                await page.keyboard.insert_text(text)
        elif kind == "key":
            key = str(msg.get("key", ""))
            mods = [m for m in msg.get("modifiers", []) if m in {"Shift", "Control", "Alt", "Meta"}]
            if key in _KEYS or (mods and len(key) == 1):
                await page.keyboard.press("+".join([*mods, key]))
        elif kind == "navigate":
            url = str(msg.get("url", ""))
            if re.match(r"^https?://", url):
                await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                add_captured(session.steps, CapturedStep(BrowserStep(action="goto", url=url), f"open {url}", page_url=url))
                await self._broadcast(session, {"type": "steps", "steps": [s.public(i) for i, s in enumerate(session.steps)]})
        elif kind == "back":
            with contextlib.suppress(Exception):
                await page.go_back(wait_until="domcontentloaded", timeout=30000)

    def remove_step(self, session: RecorderSession, index: int) -> None:
        if 0 < index < len(session.steps):   # the opening goto stays
            session.steps.pop(index)

    async def _save_state(self, session: RecorderSession) -> str:
        path = self.session_path(session.platform)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        await session.context.storage_state(path=str(temporary))
        temporary.chmod(0o600)
        temporary.replace(path)
        return str(path)

    async def stop(self, session: RecorderSession, body: RecorderStopRequest) -> dict[str, Any]:
        if body.sign_in_only:
            saved_state = await self._save_state(session)
            await self.runtime.store.audit("platform", session.platform, "sign_in_saved", {"actor": session.actor})
            await self._close(session)
            return {"workflow": None, "sign_in_only": True, "platform": session.platform,
                    "session_state": saved_state, "videos": 0}
        kept = [(i, s) for i, s in enumerate(session.steps) if i not in set(body.removed)]
        for i, s in kept:
            if s.sensitive and not _ENV_NAME.fullmatch(body.sensitive_env.get(i, "")):
                raise HTTPException(status_code=422, detail=f"Step {i} ({s.describe}) needs a secret name, e.g. {session.platform.upper()}_PASSWORD")
        if len(kept) < 2:
            raise HTTPException(status_code=422, detail="Record at least one action besides opening the page")
        saved_state = ""
        if body.save_session:
            saved_state = await self._save_state(session)
        recording = await self.workflows.start_recording(session.platform, session.name, session.actor, 2)
        for i, s in kept:
            await self.workflows.add_step(recording.session_id, s.step, sensitive_env=body.sensitive_env.get(i) if s.sensitive else None)
        # a recording needs at least one verification: check the page the person finished on
        final_url = getattr(session.page, "url", "")
        # a saved PDF is fetched, not clicked, on replay: the robot is still on the page that links it
        if kept and kept[-1][1].step.action == "save_document" and kept[-1][1].page_url:
            final_url = kept[-1][1].page_url
        if final_url.startswith("http"):
            pattern = re.sub(r"\?.*$", "", final_url)
            await self.workflows.add_step(recording.session_id, BrowserStep(action="wait_for_url", url=pattern + "*"), verification=True)
        workflow = await self.workflows.complete_recording(recording.session_id)
        await self.runtime.store.audit("workflow", workflow.workflow_id, "recorded_in_console", {
            "platform": session.platform, "name": session.name, "steps": len(kept), "session_saved": bool(saved_state),
        })
        videos = await self._close(session, keep_video_as=workflow.workflow_id)
        return {"workflow": workflow.model_dump(mode="json"), "session_state": saved_state, "videos": videos}

    async def cancel(self, session: RecorderSession) -> None:
        await self._close(session)

    async def _close(self, session: RecorderSession, keep_video_as: str | None = None) -> int:
        """Close the browser. With keep_video_as, keep the film of each page as <id>.webm, <id>_tab2.webm, ...
        Returns how many videos were kept."""
        session.closed = True
        await self._broadcast(session, {"type": "closed"})
        for ws in list(session.subscribers):
            with contextlib.suppress(Exception):
                await ws.close()
        session.subscribers.clear()
        if session.context is not None:   # closing the context finishes the video files
            with contextlib.suppress(Exception):
                await session.context.close()
        kept = 0
        if keep_video_as:
            VIDEO_DIR.mkdir(parents=True, exist_ok=True)
            for number, page in enumerate(session.video_pages, start=1):
                target = VIDEO_DIR / (f"{keep_video_as}.webm" if number == 1 else f"{keep_video_as}_tab{number}.webm")
                try:
                    if page.video is not None:
                        await page.video.save_as(str(target))
                        kept += 1
                except Exception as exc:  # noqa: BLE001 - a lost video must not lose the workflow
                    log.warning("Could not keep video %s: %s", target.name, exc)
            prune_videos()
        for obj, method in ((session.browser, "close"), (session.playwright, "stop")):
            if obj is not None:
                with contextlib.suppress(Exception):
                    await getattr(obj, method)()
        shutil.rmtree(VIDEO_TMP / session.session_id, ignore_errors=True)
        self.sessions.pop(session.session_id, None)
        return kept

    # ---- Run replay with the saved sign-in -------------------------------------------------------------
    async def start_replay(self, workflow_id: str, actor: str) -> ReplayRun:
        workflow = await self.workflows.get(workflow_id)
        if workflow is None:
            raise HTTPException(status_code=404, detail="Unknown workflow")
        if any(r.status == "running" for r in self.replays.values()):
            raise HTTPException(status_code=429, detail="A replay is already running; wait for it to finish")
        if len([s for s in self.sessions.values() if not s.closed]) >= MAX_SESSIONS:
            raise HTTPException(status_code=429, detail="Too many browsers are open; stop a recording first")
        state = self.session_path(workflow.platform)
        run = ReplayRun(
            uuid.uuid4().hex, workflow.workflow_id, workflow.platform, workflow.name, workflow.version, actor,
            session_used=state.exists(), steps_total=len(workflow.steps) + len(workflow.verify),
        )
        self.replays[run.run_id] = run
        for old in sorted(self.replays.values(), key=lambda r: r.started_at)[:-MAX_REPLAYS]:
            self.replays.pop(old.run_id, None)
        task = asyncio.create_task(self._run_replay(run, workflow, state))
        self._replay_tasks.add(task)
        task.add_done_callback(self._replay_tasks.discard)
        return run

    def replay(self, run_id: str) -> ReplayRun:
        run = self.replays.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Unknown replay")
        return run

    async def _run_replay(self, run: ReplayRun, workflow: Any, state: Path) -> None:
        from playwright.async_api import async_playwright
        from .adapters.playwright_browser import PlaywrightBase
        from .config import BrowserConfig
        video_tmp = VIDEO_TMP / f"replay-{run.run_id}"
        playwright = browser = context = page = None
        failure: Exception | None = None
        status, detail = "failed", ""
        try:
            playwright = await async_playwright().start()
            browser = await playwright.chromium.launch(headless=True)
            context = await browser.new_context(
                viewport=VIEWPORT, storage_state=str(state) if run.session_used else None,
                record_video_dir=str(video_tmp), record_video_size=VIDEO_SIZE,
            )
            page = await context.new_page()
            runner = PlaywrightBase(BrowserConfig(timeout_ms=30000), system=workflow.platform)

            async def sink(content: bytes, filename: str, step: BrowserStep, source_url: str) -> None:
                run.documents.append(await self._submit_document(run, workflow, content, filename, step, source_url))

            runner.document_sink = sink
            steps = [*workflow.steps, *workflow.verify]
            for index, step in enumerate(steps, start=1):
                run.step, run.current = index, _plain(step)
                await runner._execute_steps(page, [step])
        except Exception as exc:  # noqa: BLE001 - every failure becomes evidence, never a crash
            failure = exc
            signed_out = isinstance(exc, _auth_errors())
            if not signed_out and page is not None:
                with contextlib.suppress(Exception):
                    signed_out = bool(await page.evaluate(_SIGNED_OUT_JS))
            if signed_out:
                status = "signed_out"
                detail = (f"The saved sign-in for {run.platform} has expired or is missing. "
                          "Use Record in browser once and sign in; the new sign-in is kept for replays.")
            else:
                detail = f"Step {run.step} ({run.current}): {_short_error(exc)}"
        else:
            status = "passed"
            saved = f", {len(run.documents)} document(s) sent to document intelligence" if run.documents else ""
            detail = f"All {run.steps_total} steps passed with the saved sign-in{saved}"
        finally:
            if context is not None:
                with contextlib.suppress(Exception):
                    await context.close()
            if page is not None and page.video is not None:
                with contextlib.suppress(Exception):
                    REPLAY_DIR.mkdir(parents=True, exist_ok=True)
                    await page.video.save_as(str(REPLAY_DIR / f"{run.run_id}.webm"))
                    run.video = True
                    prune_videos(REPLAY_DIR, MAX_REPLAYS)
            for obj, method in ((browser, "close"), (playwright, "stop")):
                if obj is not None:
                    with contextlib.suppress(Exception):
                        await getattr(obj, method)()
            shutil.rmtree(video_tmp, ignore_errors=True)
            # only now (video saved) is the run reported finished: the console stops polling at that point
            run.detail, run.finished_at, run.status = detail or run.detail, time.time(), status
        # the run counts toward the release gate like any other replay evidence
        try:
            detail = f"Console replay {run.run_id[:8]} by {run.actor}: {run.detail}"[:4000]
            await self.workflows.record_replay(run.workflow_id, run.status == "passed", detail)
            run.evidence_recorded = True
        except Exception as exc:  # noqa: BLE001 - e.g. an active workflow takes no more evidence
            log.info("Replay %s not recorded as evidence: %s", run.run_id, exc)
        with contextlib.suppress(Exception):
            await self.runtime.store.audit("workflow", run.workflow_id, "console_replay", {
                "run_id": run.run_id, "status": run.status, "actor": run.actor,
                "session_used": run.session_used, "documents": len(run.documents),
            })
        if failure is not None:
            log.info("Replay %s of %s/%s ended %s", run.run_id, run.platform, run.name, run.status)

    async def _submit_document(
        self, run: ReplayRun, workflow: Any, content: bytes, filename: str, step: BrowserStep, source_url: str,
    ) -> dict[str, Any]:
        from .models import BridgeEvent
        control = getattr(self.runtime, "control_plane", None)
        documents = self.runtime.config.documents
        source, trigger, hints = document_target(
            step.value or default_document_source(self.runtime.config),
            list(documents.triggers) if documents.enabled else [],
        )
        record = {"file": filename, "bytes": len(content), "from": urlsplit_path(source_url), "source": source, **hints}
        if control is None or trigger is None:
            return {**record, "status": "kept", "detail": f"No document intake named {source or '(none)'}"}
        if len(content) > self.runtime.config.documents.max_file_bytes:
            raise ValueError(f"{filename} is larger than the document size limit")
        reference, _ = control.document_repository.put(content)
        stem = re.sub(r"\.pdf$", "", filename, flags=re.I)
        event = BridgeEvent(
            event_type=trigger.event_type, origin=source, source_record_id=f"{workflow.name}:{stem}",
            source_version=run.run_id[:12], payload={"document_id": stem, "document_ref": reference, **hints},
        )
        job = await control.submit_document(event)
        return {**record, "status": "submitted", "job_id": job.job_id, "document_id": job.document_id}

    async def _reap(self) -> None:
        while self.sessions:
            await asyncio.sleep(30)
            for session in list(self.sessions.values()):
                if time.time() - session.last_activity > IDLE_SECONDS:
                    log.info("Closing idle recording %s", session.session_id)
                    await self._close(session)


def prune_videos(directory: Path = VIDEO_DIR, keep: int = MAX_VIDEOS) -> int:
    """Delete all but the newest `keep` recordings (a recording's extra-tab videos count with it)."""
    if not directory.exists():
        return 0
    groups: dict[str, list[Path]] = {}
    for file in directory.glob("*.webm"):
        groups.setdefault(re.sub(r"_tab\d+$", "", file.stem), []).append(file)
    ordered = sorted(groups.values(), key=lambda files: max(f.stat().st_mtime for f in files), reverse=True)
    removed = 0
    for files in ordered[keep:]:
        for file in files:
            with contextlib.suppress(OSError):
                file.unlink()
                removed += 1
    return removed


def workflow_videos(workflow_id: str, directory: Path = VIDEO_DIR) -> list[Path]:
    if not _WORKFLOW_ID.match(workflow_id):
        return []
    first = directory / f"{workflow_id}.webm"
    extra = [f for f in directory.glob(f"{workflow_id}_tab*.webm") if f.stem.rsplit("_tab", 1)[1].isdigit()]
    extra.sort(key=lambda f: int(f.stem.rsplit("_tab", 1)[1]))
    return ([first] if first.exists() else []) + extra


_PLAIN = {
    "goto": "open", "click": "click", "fill": "type into", "press": "press a key in", "select_option": "choose in",
    "wait_for_selector": "wait for", "wait_for_url": "check the address", "wait_for_timeout": "wait",
    "assert_text": "check the text", "screenshot": "screenshot", "save_document": "save the PDF",
}


def _plain(step: BrowserStep) -> str:
    target = step.url if step.action in {"goto", "wait_for_url"} else (
        step.label or step.name or step.placeholder or step.text or step.test_id or step.selector or step.url or "")
    return f"{_PLAIN.get(step.action, step.action)} {target}".strip()[:160]


def _short_error(exc: Exception) -> str:
    text = str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__
    return text[:300]


def _auth_errors() -> tuple[type[Exception], ...]:
    from .adapters.base import AuthenticationError
    return (AuthenticationError,)


def urlsplit_path(address: str) -> str:
    from urllib.parse import urlsplit
    parts = urlsplit(address or "")
    return f"{parts.netloc}{parts.path}"[:300]


def create_recorder_router(runtime: Any, access: Any, workflows: Any, router: Any = None) -> Any:
    # Pass the FastAPI app as `router` to register the routes on it directly: FastAPI 0.141's
    # include_router adds an _IncludedRouter entry that OpenTelemetry's route lookup cannot read (500).
    router = router if router is not None else APIRouter()
    loaded = load_saved_platforms(runtime.config)
    if loaded:
        log.info("Loaded apps added in the console: %s", ", ".join(sorted(loaded)))
    manager = RecorderManager(runtime, workflows)
    record_roles = Depends(access.require("developer"))

    @router.post("/api/v1/recorder", status_code=201)
    async def start(body: RecorderStartRequest, request: Request, principal=record_roles):
        session = await manager.start(body, access.actor(principal))
        return session.public()

    @router.get("/api/v1/recorder/{session_id}")
    async def get(session_id: str, principal=record_roles):
        return manager.get(session_id).public()

    @router.delete("/api/v1/recorder/{session_id}/steps/{index}")
    async def remove(session_id: str, index: int, principal=record_roles):
        session = manager.get(session_id)
        manager.remove_step(session, index)
        return session.public()

    @router.post("/api/v1/recorder/{session_id}/stop")
    async def stop(session_id: str, body: RecorderStopRequest, principal=record_roles):
        return await manager.stop(manager.get(session_id), body)

    @router.post("/api/v1/recorder/{session_id}/cancel")
    async def cancel(session_id: str, principal=record_roles):
        await manager.cancel(manager.get(session_id))
        return {"cancelled": True}

    viewer_roles = Depends(access.require("viewer", "operator", "developer", "approver"))

    @router.get("/api/v1/recorder/videos/{workflow_id}")
    async def list_videos(workflow_id: str, principal=viewer_roles):
        files = workflow_videos(workflow_id)
        return {"videos": [{"part": i, "bytes": f.stat().st_size} for i, f in enumerate(files, start=1)]}

    @router.get("/api/v1/recorder/videos/{workflow_id}/{part}")
    async def get_video(workflow_id: str, part: int, principal=viewer_roles):
        files = workflow_videos(workflow_id)
        if not 1 <= part <= len(files):
            raise HTTPException(status_code=404, detail="No video kept for this workflow")
        return FileResponse(files[part - 1], media_type="video/webm", filename=f"{workflow_id}-{part}.webm")

    replay_roles = Depends(access.require("developer", "operator"))

    @router.post("/api/v1/replays", status_code=202)
    async def start_replay(body: ReplayStartRequest, principal=replay_roles):
        return (await manager.start_replay(body.workflow_id, access.actor(principal))).public()

    @router.get("/api/v1/replays")
    async def list_replays(workflow_id: str = "", principal=viewer_roles):
        runs = sorted(manager.replays.values(), key=lambda r: r.started_at, reverse=True)
        return {"items": [r.public() for r in runs if not workflow_id or r.workflow_id == workflow_id]}

    @router.get("/api/v1/replays/{run_id}")
    async def get_replay(run_id: str, principal=viewer_roles):
        return manager.replay(run_id).public()

    @router.get("/api/v1/replays/{run_id}/video")
    async def replay_video(run_id: str, principal=viewer_roles):
        run = manager.replay(run_id)
        path = REPLAY_DIR / f"{run.run_id}.webm"
        if not run.video or not path.exists():
            raise HTTPException(status_code=404, detail="No video for this replay")
        return FileResponse(path, media_type="video/webm", filename=f"replay-{run.run_id[:8]}.webm")

    @router.websocket("/api/v1/recorder/{session_id}/live")
    async def live(websocket: WebSocket, session_id: str):
        await websocket.accept()
        try:
            principal = None
            cookie = websocket.cookies.get("bridge_session", "")
            if cookie and access.oidc_enabled:
                with contextlib.suppress(Exception):
                    principal = access.decode_session(cookie)
            if principal is None:   # API-key users send the key as the first message, never in the URL
                first = await asyncio.wait_for(websocket.receive_json(), timeout=10)
                key = str(first.get("api_key", "")) if isinstance(first, dict) else ""
                if key and access.expected_key and hmac.compare_digest(key, access.expected_key):
                    principal = type("P", (), {"roles": (access.config.api_key_role,)})()
            if principal is None or not ({"developer", "admin"} & set(principal.roles)):
                await websocket.send_json({"type": "error", "detail": "Not allowed to record"})
                await websocket.close(code=4403)
                return
            session = manager.sessions.get(session_id)
            if session is None or session.closed:
                await websocket.send_json({"type": "error", "detail": "Recording has ended"})
                await websocket.close(code=4404)
                return
            session.subscribers.add(websocket)
            await websocket.send_json({"type": "ready", **session.public()})
            with contextlib.suppress(Exception):   # a fresh frame straight away
                shot = await session.page.screenshot(type="jpeg", quality=FRAME_QUALITY)
                await websocket.send_json({"type": "frame", "data": base64.b64encode(shot).decode()})
            while True:
                msg = await websocket.receive_json()
                if isinstance(msg, dict) and not session.closed:
                    try:
                        await manager.handle_input(session, msg)
                    except Exception as exc:   # one bad input never ends the recording
                        await websocket.send_json({"type": "notice", "detail": f"{msg.get('type')}: {exc.__class__.__name__}"})
        except (WebSocketDisconnect, asyncio.TimeoutError):
            pass
        finally:
            for s in manager.sessions.values():
                s.subscribers.discard(websocket)

    router.recorder_manager = manager  # for tests
    return router
