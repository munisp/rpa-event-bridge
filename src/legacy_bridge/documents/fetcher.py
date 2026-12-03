from __future__ import annotations

import os
import uuid
from pathlib import Path
from urllib.parse import urljoin, urlparse

from playwright.async_api import async_playwright

from ..adapters.playwright_browser import PlaywrightBase
from ..config import DocumentsConfig
from ..models import BridgeEvent, SystemName
from ..telemetry import trace_attributes, traced_async
from .pipeline import DocumentValidationError, safe_id
from .repository import DocumentRepository


class DocumentFetcher:
    def __init__(self, config: DocumentsConfig, repository: DocumentRepository | None = None):
        self.config = config
        self.input_dir = Path(config.input_dir)
        self.input_dir.mkdir(parents=True, exist_ok=True)
        self.repository = repository or DocumentRepository(config)

    @traced_async("document.fetch.locate", "document-fetcher")
    async def locate(self, event: BridgeEvent) -> tuple[str, Path]:
        trace_attributes(bridge_event_id=event.event_id)
        document_id = safe_id(str(event.payload.get("document_id") or event.event_id))
        if event.payload.get("document_ref"):
            try:
                return document_id, self.repository.path(str(event.payload["document_ref"]))
            except ValueError as exc:
                raise DocumentValidationError(str(exc)) from exc
        if event.payload.get("document_path"):
            supplied = Path(str(event.payload["document_path"]))
            candidate = supplied if supplied.is_absolute() else self.input_dir / supplied
            resolved = candidate.resolve()
            if not resolved.is_relative_to(self.input_dir.resolve()):
                raise DocumentValidationError("document_path escapes the configured input directory")
            if not resolved.is_file():
                raise DocumentValidationError(f"Document does not exist: {resolved}")
            return document_id, resolved
        if event.payload.get("document_url"):
            path = await self._download(event, document_id)
            return document_id, path
        raise DocumentValidationError("Document event requires document_ref, document_path, or document_url")

    async def _download(self, event: BridgeEvent, document_id: str) -> Path:
        source = self.config.sources.get(event.origin)
        if source is None:
            raise DocumentValidationError(f"No document source configuration for {event.origin}")
        raw_url = str(event.payload["document_url"])
        url = urljoin(source.base_url, raw_url) if source.base_url else raw_url
        parsed = urlparse(url)
        if parsed.scheme not in ({"https", "http"} if source.allow_http else {"https"}):
            raise DocumentValidationError("Document URL scheme is not allowed")
        if parsed.hostname not in source.allowed_hosts:
            raise DocumentValidationError(f"Document host {parsed.hostname!r} is not allowlisted")
        destination = self.input_dir / f"{document_id}-{uuid.uuid4()}.document"
        downloader = _AuthenticatedDownloader(source.browser, event.origin)
        await downloader.download(url, destination, self.config.max_file_bytes)
        return destination


class _AuthenticatedDownloader(PlaywrightBase):
    @traced_async("document.fetch.download", "document-fetcher")
    async def download(self, url: str, destination: Path, max_bytes: int) -> None:
        trace_attributes(document_host=urlparse(url).hostname)
        async with async_playwright() as playwright:
            browser = None
            try:
                browser, context = await self._new_context(playwright)
                await self._new_page(context, [])
                response = await context.request.get(url, timeout=self.browser.timeout_ms)
                if not response.ok:
                    raise RuntimeError(f"Document download returned HTTP {response.status}")
                body = await response.body()
                if len(body) > max_bytes:
                    raise DocumentValidationError("Downloaded document exceeds the configured size limit")
                temporary = destination.with_name(f".{destination.name}.tmp")
                temporary.write_bytes(body)
                os.chmod(temporary, 0o600)
                os.replace(temporary, destination)
                await self._save_state(context)
            finally:
                if browser is not None:
                    await browser.close()
