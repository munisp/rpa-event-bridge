from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
from playwright.async_api import BrowserContext, Page, async_playwright, expect

from ..config import (
    BrowserConfig,
    BrowserStep,
    OperationConfig,
    PlaywrightSourceConfig,
    PlaywrightTargetConfig,
)
from ..models import ApplyResult, BridgeEvent, Observation, utc_now
from ..workflow_models import WorkflowDefinition
from .base import AuthenticationError, PermanentAdapterError, SourceAdapter, TargetAdapter
from ..observability import AUTH_FAILURES, HealthState
from ..telemetry import increment, trace_attributes, traced_async

jinja = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False)

# href of a link, src of <embed>/<iframe>, data of <object>; for anything else the nearest such element inside it
_DOCUMENT_URL_JS = """el => {
  const pick = n => n && (n.getAttribute('href') || n.getAttribute('src') || n.getAttribute('data') || '');
  const own = pick(el.closest('a[href],embed[src],iframe[src],object[data]'));
  if (own) return own;
  return pick(el.querySelector('a[href*=".pdf" i],a[href*="download" i],embed[src],iframe[src],object[data]'));
}"""
_NESTED_PDF = re.compile(
    r'(?:href|src|data)=["\']([^"\'#]*(?:\.pdf|/download/)[^"\'#]*)["\']', re.I,
)


def _document_name(disposition: str, address: str) -> str:
    match = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disposition or "", re.I)
    name = unquote(match.group(1)) if match else unquote(Path(urlsplit(address).path).name)
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "document"
    return name if name.lower().endswith(".pdf") else f"{name}.pdf"


def render(
    value: str,
    event: BridgeEvent | None = None,
    operation: str | None = None,
    mapped_record_id: str | None = None,
) -> str:
    context: dict[str, Any] = {"env": dict(os.environ), "mapped_record_id": mapped_record_id}
    if event is not None:
        context.update({
            "event": event.model_dump(mode="json"),
            "payload": event.payload,
            "source_record_id": event.source_record_id,
        })
    if operation is not None:
        context["operation"] = operation
    return jinja.from_string(value).render(**context)


class PlaywrightBase:
    def __init__(
        self, browser: BrowserConfig, system: str = "unknown", health: HealthState | None = None
    ):
        self.browser = browser
        self.system = system
        self.health = health

    @traced_async("playwright.steps", "browser")
    async def _execute_steps(
        self,
        page: Page,
        steps: list[BrowserStep],
        event: BridgeEvent | None = None,
        mapped_record_id: str | None = None,
    ) -> None:
        for original_step in steps:
            timeout = original_step.timeout_ms or self.browser.timeout_ms
            rendered = {
                field: render(getattr(original_step, field), event, mapped_record_id=mapped_record_id)
                for field in ("selector", "role", "label", "text", "test_id", "placeholder", "name")
                if getattr(original_step, field) is not None
            }
            rendered["selector_candidates"] = [
                render(candidate, event, mapped_record_id=mapped_record_id)
                for candidate in original_step.selector_candidates
            ]
            step = original_step.model_copy(update=rendered)
            value = render(step.value, event, mapped_record_id=mapped_record_id) if step.value is not None else None
            url = render(step.url, event, mapped_record_id=mapped_record_id) if step.url else None
            if step.action == "goto":
                if not url:
                    raise PermanentAdapterError("goto requires url")
                await page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            elif step.action in {"click", "fill", "press", "select_option", "wait_for_selector", "assert_text"}:
                await self._execute_locator_action(page, step, value, timeout)
            elif step.action == "wait_for_url":
                await page.wait_for_url(self._required(url or value, "wait_for_url url"), timeout=timeout)
            elif step.action == "wait_for_timeout":
                await page.wait_for_timeout(min(int(value or timeout), self.browser.timeout_ms))
            elif step.action == "screenshot":
                path = Path(render(step.path or "artifacts/step.png", event, mapped_record_id=mapped_record_id))
                path.parent.mkdir(parents=True, exist_ok=True)
                await page.screenshot(path=str(path), full_page=True)
            elif step.action == "save_document":
                content, filename, source_url = await self._fetch_document(page, step, url, timeout)
                sink = getattr(self, "document_sink", None)
                if sink is not None:
                    await sink(content, filename, step, source_url)
                else:
                    path = Path(render(step.path or f"artifacts/documents/{filename}", event, mapped_record_id=mapped_record_id))
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content)

    @staticmethod
    def _locator(page: Page, step: BrowserStep, fallback: str | None = None):
        if fallback is not None:
            return page.locator(fallback)
        if step.role:
            return page.get_by_role(step.role, name=step.name, exact=step.exact)
        if step.label:
            return page.get_by_label(step.label, exact=step.exact)
        if step.text:
            return page.get_by_text(step.text, exact=step.exact)
        if step.test_id:
            return page.get_by_test_id(step.test_id)
        if step.placeholder:
            return page.get_by_placeholder(step.placeholder, exact=step.exact)
        if step.selector:
            return page.locator(step.selector)
        raise PermanentAdapterError(f"Missing locator for {step.action}")

    async def _execute_locator_action(
        self, page: Page, step: BrowserStep, value: str | None, timeout: int
    ) -> None:
        # None selects the semantic/primary locator; subsequent entries are CSS or
        # Playwright-selector fallbacks. No input values are included in errors.
        candidates: list[str | None] = [None]
        candidates.extend(step.selector_candidates)
        last_error: Exception | None = None
        for candidate in candidates:
            try:
                locator = self._locator(page, step, candidate).first
                if step.action == "click":
                    await locator.click(timeout=timeout)
                elif step.action == "fill":
                    await locator.fill(value or "", timeout=timeout)
                elif step.action == "press":
                    await locator.press(value or "", timeout=timeout)
                elif step.action == "select_option":
                    await locator.select_option(value or "", timeout=timeout)
                elif step.action == "wait_for_selector":
                    await locator.wait_for(timeout=timeout)
                elif step.action == "assert_text":
                    await expect(locator).to_contain_text(value or "", timeout=timeout)
                trace_attributes(bridge_selector_fallback=candidate is not None)
                return
            except Exception as exc:
                last_error = exc
        raise PermanentAdapterError(
            f"All {len(candidates)} locator candidates failed for {step.action}; workflow review required"
        ) from last_error

    async def _document_url(self, page: Page, step: BrowserStep, url: str | None, timeout: int) -> str:
        """Where the PDF lives: the link's href, an embedded viewer's src/data, or the recorded address."""
        candidates: list[str | None] = [None, *step.selector_candidates]
        has_locator = any(getattr(step, key) for key in ("selector", "role", "label", "text", "test_id", "placeholder"))
        for candidate in candidates if (has_locator or step.selector_candidates) else []:
            try:
                locator = self._locator(page, step, candidate).first
                await locator.wait_for(state="attached", timeout=min(timeout, 10000))
                found = await locator.evaluate(_DOCUMENT_URL_JS)
                if found:
                    return urljoin(page.url, found)
            except Exception:  # noqa: BLE001 - try the next locator, then the recorded address
                continue
        if url:
            return urljoin(page.url, url)
        raise PermanentAdapterError("save_document found no link or embedded document; workflow review required")

    async def _fetch_document(
        self, page: Page, step: BrowserStep, url: str | None, timeout: int
    ) -> tuple[bytes, str, str]:
        """Download the document with the browser's own cookies (the saved sign-in), never by clicking it,
        so the robot's page stays where it is. A sign-in page instead of a PDF is reported as such."""
        address = await self._document_url(page, step, url, timeout)
        tried: set[str] = set()
        for _ in range(2):
            tried.add(address)
            response = await page.context.request.get(address, timeout=timeout, max_redirects=5)
            body = await response.body()
            if response.ok and body[:5] == b"%PDF-":
                return body, _document_name(response.headers.get("content-disposition", ""), response.url), response.url
            # an attachment "view" page (e.g. Redmine /attachments/12) links to the real file: follow it once
            text = body[:400000].decode("utf-8", "ignore") if b"<" in body[:200] else ""
            if not response.ok or not text:
                break
            if re.search(r'type=["\']password["\']', text, re.I):
                raise AuthenticationError("The page asked for a password: the saved sign-in has expired")
            nested = next((urljoin(response.url, m) for m in _NESTED_PDF.findall(text) if urljoin(response.url, m) not in tried), None)
            if nested is None:
                break
            address = nested
        raise PermanentAdapterError(f"save_document did not receive a PDF from {urlsplit(address).path or address}")

    @staticmethod
    def _required(value: str | None, label: str) -> str:
        if not value:
            raise PermanentAdapterError(f"Missing {label}")
        return value

    async def _new_context(self, playwright) -> tuple[Any, BrowserContext]:
        browser = await playwright.chromium.launch(headless=self.browser.headless)
        storage_state = None
        if self.browser.storage_state and Path(self.browser.storage_state).exists():
            storage_state = self.browser.storage_state
        context = await browser.new_context(storage_state=storage_state)
        context.set_default_timeout(self.browser.timeout_ms)
        return browser, context

    async def _save_state(self, context: BrowserContext) -> None:
        if self.browser.storage_state:
            path = Path(self.browser.storage_state)
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f".{path.name}.{uuid.uuid4()}.tmp")
            await context.storage_state(path=str(temporary))
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)

    @traced_async("playwright.authenticate", "browser")
    async def _new_page(
        self,
        context: BrowserContext,
        before: list[BrowserStep],
        event: BridgeEvent | None = None,
        mapped_record_id: str | None = None,
    ) -> Page:
        page = await context.new_page()
        trace_attributes(bridge_system=self.system)
        auth = self.browser.authentication
        if auth:
            try:
                await page.goto(
                    render(auth.check_url, event, mapped_record_id=mapped_record_id),
                    wait_until="domcontentloaded",
                    timeout=self.browser.timeout_ms,
                )
                authenticated = False
                for selector in [auth.authenticated_selector, *auth.authenticated_selector_candidates]:
                    try:
                        await page.wait_for_selector(selector, timeout=auth.check_timeout_ms)
                        authenticated = True
                        break
                    except Exception:
                        continue
                if not authenticated:
                    raise TimeoutError("No authenticated-session selector matched")
            except Exception:
                # Login is attempted only after the session probe fails. MFA/CAPTCHA
                # challenges remain an operations-owned attended recovery path.
                try:
                    await self._execute_steps(page, auth.login_steps, event, mapped_record_id)
                    authenticated = False
                    for selector in [auth.authenticated_selector, *auth.authenticated_selector_candidates]:
                        try:
                            await page.wait_for_selector(selector, timeout=self.browser.timeout_ms)
                            authenticated = True
                            break
                        except Exception:
                            continue
                    if not authenticated:
                        raise TimeoutError("Authentication succeeded but no authenticated-session selector matched")
                except Exception as exc:
                    AUTH_FAILURES.labels(self.system).inc()
                    increment("legacy_bridge_auth_failures_total", {"system": self.system})
                    if self.health:
                        self.health.auth_status(self.system, False, str(exc))
                    raise AuthenticationError(
                        f"Authentication failed for {self.system}; attended recovery may be required"
                    ) from exc
            if self.health:
                self.health.auth_status(self.system, True)
            await self._save_state(context)
        await self._execute_steps(page, before, event, mapped_record_id)
        return page

    async def _failure_screenshot(self, page: Page | None, label: str) -> None:
        if page is None:
            return
        try:
            directory = Path(self.browser.screenshot_dir)
            directory.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=str(directory / f"{label}-{uuid.uuid4()}.png"), full_page=True)
        except Exception:
            pass


class PlaywrightTargetAdapter(PlaywrightBase, TargetAdapter):
    def __init__(
        self, config: PlaywrightTargetConfig, system: str = "unknown", health: HealthState | None = None,
        store=None,
    ):
        super().__init__(config.browser, system, health)
        self.config = config
        self.store = store

    @traced_async("playwright.target.apply", "browser")
    async def apply(
        self, operation: str, event: BridgeEvent, mapped_record_id: str | None = None
    ) -> ApplyResult:
        trace_attributes(bridge_system=self.system, bridge_operation=operation, bridge_event_id=event.event_id)
        configured = self.config.operations.get(operation)
        if configured is None:
            raise PermanentAdapterError(f"Operation {operation!r} is not configured")
        workflow = None
        if configured.workflow_name:
            if self.store is None:
                raise PermanentAdapterError("Registry-backed workflows require a state store")
            workflow = await self.store.get_active_workflow(self.system, configured.workflow_name)
            if workflow is None:
                raise PermanentAdapterError(
                    f"No active workflow {configured.workflow_name!r} exists for {self.system}"
                )
            operation_config = workflow.to_operation_config()
        else:
            operation_config = configured
        return await self._apply_operation(
            operation_config, operation, event, mapped_record_id, workflow,
        )

    async def replay_workflow(
        self, workflow: WorkflowDefinition, event: BridgeEvent, mapped_record_id: str | None = None
    ) -> ApplyResult:
        """Replay an explicit draft/canary version; never substitute the active version."""
        return await self._apply_operation(
            workflow.to_operation_config(), workflow.name, event, mapped_record_id, workflow,
        )

    async def _apply_operation(
        self, operation_config: OperationConfig, operation: str, event: BridgeEvent,
        mapped_record_id: str | None, workflow: WorkflowDefinition | None,
    ) -> ApplyResult:
        target_record_id = render(
            operation_config.target_record_id, event, operation, mapped_record_id
        )
        page = None
        async with async_playwright() as playwright:
            browser = None
            try:
                browser, context = await self._new_context(playwright)
                page = await self._new_page(context, self.config.before, event, mapped_record_id)
                await self._execute_steps(page, operation_config.steps, event, mapped_record_id)
                target_record_id = await self._resolve_target_id(page, operation_config, target_record_id)
                await self._execute_steps(page, operation_config.verify, event, mapped_record_id)
                await self._save_state(context)
            except PermanentAdapterError:
                await self._failure_screenshot(page, "target-configuration")
                raise
            except Exception:
                await self._failure_screenshot(page, "target-failure")
                raise
            finally:
                if browser is not None:
                    await browser.close()
        receipt = {
            "adapter": "playwright", "operation": operation, "verified": bool(operation_config.verify),
        }
        if workflow:
            receipt.update({
                "workflow_name": workflow.name, "workflow_version": workflow.version,
                "workflow_id": workflow.workflow_id,
            })
            trace_attributes(bridge_workflow_version=workflow.version)
        return ApplyResult(
            target_record_id=target_record_id,
            target_version=utc_now().isoformat(),
            receipt=receipt,
        )

    async def _resolve_target_id(
        self, page: Page, config: OperationConfig, current: str
    ) -> str:
        if config.target_id_from_url_regex:
            match = re.search(config.target_id_from_url_regex, page.url)
            if not match:
                raise PermanentAdapterError(f"Could not capture target record ID from URL {page.url}")
            return match.group(1) if match.groups() else match.group(0)
        if config.target_id_selector:
            for selector in [config.target_id_selector, *config.target_id_selector_candidates]:
                try:
                    locator = page.locator(selector).first
                    value = (
                        await locator.get_attribute(config.target_id_attribute)
                        if config.target_id_attribute else await locator.inner_text()
                    )
                    if value and value.strip():
                        return value.strip()
                except Exception:
                    continue
            raise PermanentAdapterError("Captured target record ID is empty or no selector matched")
        return current


class PlaywrightSourceAdapter(PlaywrightBase, SourceAdapter):
    def __init__(
        self, config: PlaywrightSourceConfig, system: str, health: HealthState | None = None
    ):
        super().__init__(config.browser, system, health)
        self.config = config
        self.system = system

    @traced_async("playwright.source.fetch", "browser")
    async def fetch(self) -> list[Observation]:
        trace_attributes(bridge_system=self.system)
        poll = self.config.poll
        page = None
        observations: list[Observation] = []
        async with async_playwright() as playwright:
            browser = None
            try:
                browser, context = await self._new_context(playwright)
                page = await self._new_page(context, poll.before)
                await page.goto(poll.url, wait_until="domcontentloaded", timeout=self.browser.timeout_ms)
                await page.wait_for_selector(poll.row_selector, timeout=self.browser.timeout_ms)
                rows = await page.locator(poll.row_selector).all()
                for row in rows[: poll.limit]:
                    record_id = await self._extract_id(row)
                    payload = {
                        field: (await row.locator(selector).first.inner_text()).strip()
                        for field, selector in poll.fields.items()
                    }
                    version = await self._extract_version(row, payload)
                    observations.append(Observation(
                        system=self.system,
                        record_id=record_id,
                        version=version,
                        event_type=poll.event_type,
                        payload=payload,
                    ))
                await self._save_state(context)
            except Exception:
                await self._failure_screenshot(page, "source-failure")
                raise
            finally:
                if browser is not None:
                    await browser.close()
        return observations

    async def _extract_id(self, row) -> str:
        poll = self.config.poll
        if poll.record_id_attribute:
            value = await row.get_attribute(poll.record_id_attribute)
        elif poll.record_id_selector:
            value = await row.locator(poll.record_id_selector).first.inner_text()
        else:
            raise PermanentAdapterError("Poll requires record_id_attribute or record_id_selector")
        if not value or not value.strip():
            raise PermanentAdapterError("A polled row has no record ID")
        return value.strip()

    async def _extract_version(self, row, payload: dict[str, Any]) -> str:
        poll = self.config.poll
        value = None
        if poll.version_attribute:
            value = await row.get_attribute(poll.version_attribute)
        elif poll.version_selector:
            value = await row.locator(poll.version_selector).first.inner_text()
        if value and value.strip():
            return value.strip()
        from ..models import payload_fingerprint
        return f"sha256:{payload_fingerprint(payload)}"

    async def acknowledge(self, observation: Observation) -> None:
        return None
