"""Save-document steps and console replays that start with the saved sign-in."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from legacy_bridge.adapters.base import AuthenticationError, PermanentAdapterError
from legacy_bridge.adapters.playwright_browser import PlaywrightBase, _document_name
from legacy_bridge.config import BrowserConfig, BrowserStep
from legacy_bridge import recorder as rec

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
COOKIE = "session=signed-in"


class Site(BaseHTTPRequestHandler):
    """A tiny legacy app: an issue page links an attachment view page, which links the real download."""

    def log_message(self, *args):  # quiet
        pass

    def _send(self, body: bytes, kind: str = "text/html", extra: dict | None = None, code: int = 200):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        signed_in = COOKIE in (self.headers.get("Cookie") or "")
        if not signed_in:
            return self._send(b'<form><input name="user"><input type="password" name="pw"></form>')
        if self.path == "/issues/7":
            return self._send(b'<h1>Issue 7</h1><a class="icon-attachment" href="/attachments/5/invoice%20INV-77.pdf">invoice INV-77.pdf</a>')
        if self.path == "/issues/8":   # Redmine style: the file name is the link text, the href is a view page
            return self._send(b'<h1>Issue 8</h1><div class="attachments"><a href="/attachments/5">invoice INV-77.pdf</a></div>')
        if self.path == "/attachments/5" or self.path.startswith("/attachments/5/"):
            return self._send(b'<p>Preview</p><a href="/attachments/download/5/invoice%20INV-77.pdf">Download</a>')
        if self.path.startswith("/attachments/download/5/"):
            return self._send(PDF, "application/pdf", {"Content-Disposition": 'attachment; filename="invoice INV-77.pdf"'})
        if self.path == "/not-a-pdf":
            return self._send(b"<p>nothing here</p>")
        return self._send(b"missing", code=404)


@pytest.fixture()
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _state(tmp_path, base: str):
    path = tmp_path / "app-session.json"
    path.write_text(json.dumps({"cookies": [{
        "name": "session", "value": "signed-in", "domain": "127.0.0.1", "path": "/",
        "expires": -1, "httpOnly": True, "secure": False, "sameSite": "Lax",
    }], "origins": []}))
    return path


async def _run(steps, storage_state=None):
    from playwright.async_api import async_playwright
    saved = []
    runner = PlaywrightBase(BrowserConfig(timeout_ms=10000), system="app")

    async def sink(content, filename, step, source_url):
        saved.append((content, filename, source_url))

    runner.document_sink = sink
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(storage_state=str(storage_state) if storage_state else None)
        page = await context.new_page()
        try:
            await runner._execute_steps(page, steps)
            return saved, page.url
        finally:
            await browser.close()


def test_captured_pdf_link_becomes_save_document():
    step, sensitive, words = rec.step_from_capture({
        "action": "save_document", "role": "link", "name": "invoice INV-77.pdf",
        "url": "http://app/attachments/5/invoice.pdf", "value": "supplier_invoices",
        "candidates": ['a[href="/attachments/5/invoice.pdf"]'], "describe": "save PDF invoice.pdf",
    })
    assert step.action == "save_document" and step.role == "link" and step.name == "invoice INV-77.pdf"
    assert step.url == "http://app/attachments/5/invoice.pdf" and step.value == "supplier_invoices"
    assert not sensitive and words == "save PDF invoice.pdf"


def test_captured_document_without_role_uses_css():
    step, _, _ = rec.step_from_capture({"action": "save_document", "candidates": ["embed#viewer", "embed"]})
    assert step.selector == "embed#viewer" and step.selector_candidates == ["embed"]


def test_document_names_are_safe():
    assert _document_name('attachment; filename="invoice INV-77.pdf"', "http://x/y") == "invoice_INV-77.pdf"
    assert _document_name("", "http://x/attachments/download/5/a%20b") == "a_b.pdf"
    assert _document_name("", "http://x/../../etc/passwd") == "passwd.pdf"


def test_default_document_source_reads_first_trigger():
    trigger = SimpleNamespace(source="supplier_invoices", defaults={})
    config = SimpleNamespace(documents=SimpleNamespace(enabled=True, triggers=[trigger]))
    assert rec.default_document_source(config) == "supplier_invoices"
    trigger.defaults = {"client_id": "marina-desk-paper", "document_type": "invoice"}
    assert rec.default_document_source(config) == "supplier_invoices?client_id=marina-desk-paper&document_type=invoice"
    config.documents.enabled = False
    assert rec.default_document_source(config) == ""


def test_document_target_merges_step_hints_over_trigger_defaults():
    trigger = SimpleNamespace(source="supplier_invoices", defaults={"client_id": "a", "document_type": "invoice"})
    source, found, hints = rec.document_target("supplier_invoices?client_id=b&evil=1&profile_id=p", [trigger])
    assert source == "supplier_invoices" and found is trigger
    assert hints == {"client_id": "b", "document_type": "invoice", "profile_id": "p"}
    assert rec.document_target("nowhere", [trigger])[1] is None


def test_trigger_defaults_accept_only_known_keys():
    from legacy_bridge.config import DocumentTriggerConfig
    assert DocumentTriggerConfig(source="custom_app", defaults={"client_id": "x"}).defaults == {"client_id": "x"}
    with pytest.raises(ValueError):
        DocumentTriggerConfig(source="custom_app", defaults={"content": "x"})


async def test_save_document_follows_view_page_with_saved_sign_in(site, tmp_path):
    steps = [
        BrowserStep(action="goto", url=f"{site}/issues/7"),
        BrowserStep(action="save_document", role="link", name="invoice INV-77.pdf"),
    ]
    saved, final_url = await _run(steps, _state(tmp_path, site))
    assert len(saved) == 1
    content, filename, source = saved[0]
    assert content == PDF and filename == "invoice_INV-77.pdf"
    assert "/attachments/download/5/" in source
    assert final_url.endswith("/issues/7")   # fetched, never clicked: the robot stays on the page


async def test_save_document_uses_recorded_address_when_link_is_gone(site, tmp_path):
    steps = [
        BrowserStep(action="goto", url=f"{site}/issues/7"),
        BrowserStep(action="save_document", role="link", name="renamed link",
                    url=f"{site}/attachments/download/5/x.pdf", timeout_ms=1500),
    ]
    saved, _ = await _run(steps, _state(tmp_path, site))
    assert saved[0][0] == PDF


async def test_expired_sign_in_is_reported_as_authentication(site):
    steps = [BrowserStep(action="save_document", url=f"{site}/attachments/download/5/x.pdf")]
    with pytest.raises(AuthenticationError):
        await _run(steps, None)


async def test_html_instead_of_pdf_is_refused(site, tmp_path):
    steps = [BrowserStep(action="save_document", url=f"{site}/not-a-pdf")]
    with pytest.raises(PermanentAdapterError):
        await _run(steps, _state(tmp_path, site))


class FakeWorkflows:
    def __init__(self, workflow):
        self.workflow = workflow
        self.evidence = []

    async def get(self, workflow_id):
        return self.workflow if workflow_id == self.workflow.workflow_id else None

    async def record_replay(self, workflow_id, successful, detail=""):
        self.evidence.append((workflow_id, successful, detail))


class FakeControl:
    def __init__(self):
        self.stored, self.events = [], []
        self.document_repository = SimpleNamespace(put=self._put)

    def _put(self, content):
        self.stored.append(content)
        return f"ref{len(self.stored)}", None

    async def submit_document(self, event):
        self.events.append(event)
        return SimpleNamespace(job_id=f"job-{event.event_id[:6]}", document_id=event.payload["document_id"])


def _runtime(control):
    trigger = SimpleNamespace(source="supplier_invoices", event_type="document.uploaded",
                              defaults={"client_id": "marina-desk-paper", "document_type": "invoice"})
    audits = []

    async def audit(*args):
        audits.append(args)

    config = SimpleNamespace(documents=SimpleNamespace(enabled=True, triggers=[trigger], max_file_bytes=10_000_000))
    return SimpleNamespace(config=config, control_plane=control, store=SimpleNamespace(audit=audit), audits=audits)


def _workflow(site, steps):
    return SimpleNamespace(
        workflow_id="0" * 32, platform="redmine", name="fetch_invoice", version=1,
        steps=steps, verify=[BrowserStep(action="wait_for_url", url=f"{site}/issues/7*")],
    )


async def _replay(manager, workflow_id):
    run = await manager.start_replay(workflow_id, "tester")
    for _ in range(200):
        if run.finished_at and run.evidence_recorded is not None and not manager._replay_tasks:
            break
        await asyncio.sleep(0.1)
    return run


async def test_console_replay_signed_in_sends_pdf_to_document_intelligence(site, tmp_path, monkeypatch):
    monkeypatch.setattr(rec, "SESSION_DIR", tmp_path)
    monkeypatch.setattr(rec, "REPLAY_DIR", tmp_path / "replays")
    monkeypatch.setattr(rec, "VIDEO_TMP", tmp_path / "vt")
    (tmp_path / "redmine-session.json").write_text(_state(tmp_path, site).read_text())
    control = FakeControl()
    workflow = _workflow(site, [
        BrowserStep(action="goto", url=f"{site}/issues/7"),
        BrowserStep(action="save_document", role="link", name="invoice INV-77.pdf", value="supplier_invoices"),
    ])
    workflows = FakeWorkflows(workflow)
    manager = rec.RecorderManager(_runtime(control), workflows)
    run = await _replay(manager, workflow.workflow_id)
    assert run.status == "passed", run.detail
    assert run.session_used and run.video and (tmp_path / "replays" / f"{run.run_id}.webm").exists()
    assert control.stored == [PDF]
    event = control.events[0]
    assert event.origin == "supplier_invoices" and event.payload == {
        "document_id": "invoice_INV-77", "document_ref": "ref1", "client_id": "marina-desk-paper", "document_type": "invoice"}
    assert run.documents[0]["status"] == "submitted" and run.documents[0]["file"] == "invoice_INV-77.pdf"
    assert workflows.evidence[0][1] is True and run.evidence_recorded


async def test_console_replay_without_sign_in_says_so(site, tmp_path, monkeypatch):
    monkeypatch.setattr(rec, "SESSION_DIR", tmp_path)
    monkeypatch.setattr(rec, "REPLAY_DIR", tmp_path / "replays")
    monkeypatch.setattr(rec, "VIDEO_TMP", tmp_path / "vt")
    control = FakeControl()
    workflow = _workflow(site, [
        BrowserStep(action="goto", url=f"{site}/issues/7"),
        BrowserStep(action="save_document", role="link", name="invoice INV-77.pdf", timeout_ms=1500),
    ])
    workflows = FakeWorkflows(workflow)
    manager = rec.RecorderManager(_runtime(control), workflows)
    run = await _replay(manager, workflow.workflow_id)
    assert run.status == "signed_out" and not run.session_used
    assert "sign in" in run.detail and control.stored == []
    assert workflows.evidence[0][1] is False


async def test_save_sign_in_only_keeps_session_and_makes_no_workflow(tmp_path, monkeypatch):
    monkeypatch.setattr(rec, "SESSION_DIR", tmp_path)
    saved_paths, audits, closed = [], [], []

    class Context:
        async def storage_state(self, path):
            saved_paths.append(path)
            open(path, "w").write('{"cookies": [], "origins": []}')

    async def audit(*args):
        audits.append(args)

    class Workflows:
        async def start_recording(self, *args, **kwargs):
            raise AssertionError("no workflow may be created")

    manager = rec.RecorderManager(SimpleNamespace(store=SimpleNamespace(audit=audit), config=None), Workflows())

    async def fake_close(session, keep_video_as=None):
        closed.append(keep_video_as)
        return 0

    manager._close = fake_close
    session = rec.RecorderSession("s1", "redmine", "x", "tester", "http://x")
    session.context = Context()
    result = await manager.stop(session, rec.RecorderStopRequest(sign_in_only=True))
    assert result["sign_in_only"] and result["workflow"] is None
    assert (tmp_path / "redmine-session.json").exists() and oct((tmp_path / "redmine-session.json").stat().st_mode)[-3:] == "600"
    assert audits[0][2] == "sign_in_saved" and closed == [None]


async def test_recorder_records_a_click_on_a_pdf_link_as_save_document(site, tmp_path):
    from playwright.async_api import async_playwright
    captured = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(storage_state=str(_state(tmp_path, site)))
        await context.expose_binding("__rpaRecord", lambda source, msg: captured.append(msg))
        await context.add_init_script(rec.CAPTURE_SCRIPT)
        page = await context.new_page()
        await page.goto(f"{site}/issues/8")
        await page.get_by_role("link", name="invoice INV-77.pdf").click()
        await page.wait_for_timeout(500)
        await browser.close()
    docs = [m for m in captured if m.get("action") == "save_document"]
    assert len(docs) == 1 and not [m for m in captured if m.get("action") == "click"]
    step, _, words = rec.step_from_capture({**docs[0], "value": "supplier_invoices"})
    assert step.role == "link" and step.name == "invoice INV-77.pdf" and step.url == f"{site}/attachments/5"
    assert words == "save PDF invoice INV-77.pdf"
    saved, _ = await _run([BrowserStep(action="goto", url=f"{site}/issues/8"), step], _state(tmp_path, site))
    assert saved[0][0] == PDF


async def test_recording_ending_with_a_pdf_checks_the_page_that_links_it(tmp_path, monkeypatch):
    monkeypatch.setattr(rec, "SESSION_DIR", tmp_path)
    added = []

    class Workflows:
        async def start_recording(self, *args):
            return SimpleNamespace(session_id="r1")

        async def add_step(self, session_id, step, verification=False, sensitive_env=None):
            added.append((step, verification))

        async def complete_recording(self, session_id):
            return SimpleNamespace(workflow_id="w" * 32, model_dump=lambda mode=None: {})

    async def audit(*args):
        pass

    manager = rec.RecorderManager(SimpleNamespace(store=SimpleNamespace(audit=audit), config=None), Workflows())

    async def fake_close(session, keep_video_as=None):
        return 0

    manager._close = fake_close
    session = rec.RecorderSession("s1", "redmine", "x", "tester", "https://r/issues/46")
    session.page = SimpleNamespace(url="https://r/attachments/1")   # where the click went while recording
    session.steps = [
        rec.CapturedStep(BrowserStep(action="goto", url="https://r/issues/46"), "open", page_url="https://r/issues/46"),
        rec.CapturedStep(BrowserStep(action="save_document", role="link", name="INV.pdf"), "save PDF", page_url="https://r/issues/46?tab=x"),
    ]
    await manager.stop(session, rec.RecorderStopRequest(save_session=False))
    checks = [step for step, verification in added if verification]
    assert checks[0].action == "wait_for_url" and checks[0].url == "https://r/issues/46*"
