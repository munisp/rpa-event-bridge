from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import tempfile
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import httpx
import pypdfium2 as pdfium
from pydantic import BaseModel, Field
from pypdf import PdfReader

from ..config import DocumentsConfig
from ..models import BridgeEvent, utc_now
from ..telemetry import trace_attributes, traced_async
from .base import DocumentTriggerLike


class DocumentValidationError(ValueError):
    """Unsafe or unsupported input; retries cannot repair it."""


class ExtractionOutput(BaseModel):
    engine: str
    text: str = ""
    markdown: str = ""
    structured: dict[str, Any] = Field(default_factory=dict)
    fields: dict[str, Any] = Field(default_factory=dict)
    confidence: float = 1.0
    review_required: bool = False


class Extractor(ABC):
    @abstractmethod
    async def extract(self, path: Path) -> ExtractionOutput: ...


class DoclingExtractor(Extractor):
    @traced_async("document.docling.extract", "document-intelligence")
    async def extract(self, path: Path) -> ExtractionOutput:
        return await asyncio.to_thread(self._convert, path)

    @staticmethod
    def _convert(path: Path) -> ExtractionOutput:
        try:
            from docling.document_converter import DocumentConverter
        except ImportError as exc:
            raise RuntimeError("Docling is not installed; install legacy-event-bridge[documents]") from exc
        result = DocumentConverter().convert(str(path))
        document = result.document
        markdown = document.export_to_markdown()
        structured = document.export_to_dict() if hasattr(document, "export_to_dict") else {}
        text = markdown.strip()
        return ExtractionOutput(
            engine="docling",
            text=text,
            markdown=markdown,
            structured=structured,
            confidence=0.95 if text else 0.0,
            review_required=not bool(text),
        )


class PaddleOCRExtractor(Extractor):
    def __init__(self, language: str = "en", device: str = "cpu"):
        self.language = language
        self.device = device

    @traced_async("document.paddleocr.extract", "document-intelligence")
    async def extract(self, path: Path) -> ExtractionOutput:
        trace_attributes(document_language=self.language, document_device=self.device)
        return await asyncio.to_thread(self._ocr, path)

    def _ocr(self, path: Path) -> ExtractionOutput:
        try:
            from paddleocr import PaddleOCR
        except ImportError as exc:
            raise RuntimeError("PaddleOCR is not installed; install legacy-event-bridge[documents]") from exc
        engine = PaddleOCR(
            lang=self.language,
            device=self.device,
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
        )
        texts: list[str] = []
        scores: list[float] = []
        with tempfile.TemporaryDirectory(prefix="bridge-ocr-") as directory:
            pdf = pdfium.PdfDocument(str(path))
            try:
                for index in range(len(pdf)):
                    image_path = Path(directory) / f"page-{index + 1}.png"
                    page = pdf[index]
                    try:
                        page.render(scale=2).to_pil().save(image_path, format="PNG")
                    finally:
                        page.close()
                    for result in engine.predict(str(image_path)):
                        raw = result.json
                        if callable(raw):
                            raw = raw()
                        data = raw.get("res", raw) if isinstance(raw, dict) else {}
                        page_texts = data.get("rec_texts", [])
                        page_scores = data.get("rec_scores", [])
                        texts.extend(str(item) for item in page_texts)
                        scores.extend(float(item) for item in page_scores)
            finally:
                pdf.close()
        text = "\n".join(texts).strip()
        confidence = sum(scores) / len(scores) if scores else 0.0
        return ExtractionOutput(
            engine="paddleocr",
            text=text,
            markdown=text,
            confidence=confidence,
            review_required=not bool(text),
        )


class VLMResponse(BaseModel):
    fields: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    confidence: float = Field(default=0.0, ge=0, le=1)
    review_required: bool = True


class VLMExtractor:
    """OpenAI-compatible VLM client, suitable for a private vLLM-style endpoint."""

    def __init__(self, config):
        self.config = config

    @traced_async("document.vlm.extract", "document-intelligence")
    async def extract(self, path: Path, text: str) -> ExtractionOutput:
        trace_attributes(vlm_model=self.config.model)
        content: list[dict[str, Any]] = [{
            "type": "text",
            "text": (
                "Analyze this business PDF. Return ONLY JSON with keys: fields (object of "
                "confident business fields), summary (string), confidence (0..1), and "
                "review_required (boolean). Do not invent values; use null when uncertain.\n\n"
                f"Extracted text:\n{text[:50000]}"
            ),
        }]
        for image in await asyncio.to_thread(self._page_images, path, self.config.max_images):
            content.append({"type": "image_url", "image_url": {"url": image}})
        headers = {}
        api_key = os.environ.get(self.config.api_key_env)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        async with httpx.AsyncClient(timeout=self.config.timeout_seconds) as client:
            response = await client.post(
                f"{self.config.base_url.rstrip('/')}/chat/completions",
                headers=headers,
                json={
                    "model": self.config.model,
                    "messages": [{"role": "user", "content": content}],
                    "temperature": 0,
                    "response_format": {"type": "json_object"},
                },
            )
            response.raise_for_status()
            payload = response.json()
        raw = payload["choices"][0]["message"]["content"]
        if not isinstance(raw, str):
            raw = json.dumps(raw)
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
        parsed = VLMResponse.model_validate(json.loads(raw))
        return ExtractionOutput(
            engine="vlm",
            text=text,
            markdown=text,
            fields=parsed.fields,
            confidence=parsed.confidence,
            review_required=parsed.review_required,
            structured={"summary": parsed.summary},
        )

    @staticmethod
    def _page_images(path: Path, limit: int) -> list[str]:
        images = []
        if limit == 0:
            return images
        pdf = pdfium.PdfDocument(str(path))
        try:
            for index in range(min(len(pdf), limit)):
                page = pdf[index]
                try:
                    image = page.render(scale=1.5).to_pil()
                    buffer = io.BytesIO()
                    image.save(buffer, format="PNG")
                    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
                    images.append(f"data:image/png;base64,{encoded}")
                finally:
                    page.close()
        finally:
            pdf.close()
        return images


class DocumentAnalysisResult(BaseModel):
    document_id: str
    sha256: str
    page_count: int
    engines: list[str]
    text: str
    markdown: str
    structured: dict[str, Any]
    fields: dict[str, Any]
    summary: str = ""
    confidence: float
    review_required: bool
    analyzed_at: str


class DocumentPipeline:
    def __init__(
        self,
        config: DocumentsConfig,
        docling: Extractor | None = None,
        paddleocr: Extractor | None = None,
        vlm: VLMExtractor | None = None,
    ):
        self.config = config
        self.docling = docling or DoclingExtractor()
        self.paddleocr = paddleocr or PaddleOCRExtractor(
            config.paddleocr.language, config.paddleocr.device
        )
        self.vlm = vlm or VLMExtractor(config.vlm)

    def validate(self, path: Path) -> tuple[str, int]:
        size = path.stat().st_size
        if size > self.config.max_file_bytes:
            raise DocumentValidationError(f"PDF exceeds {self.config.max_file_bytes} bytes")
        with path.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise DocumentValidationError("File does not have a PDF signature")
        reader = PdfReader(str(path), strict=False)
        if reader.is_encrypted:
            raise DocumentValidationError("Encrypted PDFs require an approved decryption step")
        pages = len(reader.pages)
        if pages > self.config.max_pages:
            raise DocumentValidationError(f"PDF exceeds {self.config.max_pages} pages")
        return hashlib.sha256(path.read_bytes()).hexdigest(), pages

    @traced_async("document.pipeline.analyze", "document-intelligence")
    async def analyze(self, document_id: str, path: Path) -> tuple[DocumentAnalysisResult, Path]:
        trace_attributes(document_id=document_id)
        sha256, page_count = self.validate(path)
        started = utc_now()
        outputs: list[ExtractionOutput] = []
        if self.config.docling.enabled:
            outputs.append(await self.docling.extract(path))
        base_text = "\n".join(output.text for output in outputs).strip()
        if len(base_text) < self.config.min_text_chars and self.config.paddleocr.enabled:
            outputs.append(await self.paddleocr.extract(path))
        combined_text = "\n".join(output.text for output in outputs if output.text).strip()
        current_confidence = outputs[-1].confidence if outputs else 0.0
        needs_vlm = self.config.vlm.mode == "always" or (
            self.config.vlm.mode == "fallback" and (
                current_confidence < self.config.low_confidence_threshold
                or len(combined_text) < self.config.min_text_chars
            )
        )
        if needs_vlm:
            if self.config.vlm.mode == "disabled":
                raise RuntimeError("VLM fallback is required by the current confidence policy")
            outputs.append(await self.vlm.extract(path, combined_text))
        fields: dict[str, Any] = {}
        for output in outputs:
            fields.update(output.fields)
        vlm_output = next((output for output in outputs if output.engine == "vlm"), None)
        confidence = outputs[-1].confidence if outputs else 0.0
        result = DocumentAnalysisResult(
            document_id=document_id,
            sha256=sha256,
            page_count=page_count,
            engines=[output.engine for output in outputs],
            text="\n".join(output.text for output in outputs if output.text),
            markdown=next((output.markdown for output in outputs if output.engine == "docling"), combined_text),
            structured=next((output.structured for output in outputs if output.engine == "docling"), {}),
            fields=fields,
            summary=str(vlm_output.structured.get("summary", "")) if vlm_output else "",
            confidence=confidence,
            review_required=(outputs[-1].review_required if outputs else True)
            or confidence < self.config.low_confidence_threshold,
            analyzed_at=utc_now().isoformat(),
        )
        output_dir = Path(self.config.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"{safe_id(document_id)}-{sha256[:16]}.json"
        temporary = output_path.with_name(f".{output_path.name}.{uuid.uuid4()}.tmp")
        temporary.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        os.replace(temporary, output_path)
        return result, output_path

    def result_event(
        self, trigger: DocumentTriggerLike, original: BridgeEvent, result: DocumentAnalysisResult, result_path: Path
    ) -> BridgeEvent:
        event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"document-result:{original.event_id}:{result.sha256}"))
        return BridgeEvent(
            event_id=event_id,
            event_type=trigger.result_event_type,
            origin=original.origin,
            source_record_id=original.source_record_id,
            source_version=result.sha256,
            correlation_id=original.correlation_id,
            payload={
                "document_id": result.document_id,
                "sha256": result.sha256,
                "page_count": result.page_count,
                "engines": result.engines,
                "fields": result.fields,
                "summary": result.summary,
                "confidence": result.confidence,
                "review_required": result.review_required,
                "text_preview": result.text[: self.config.max_event_text_chars],
                "result_path": str(result_path),
            },
        )


def safe_id(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]", "_", value)
    if not cleaned or cleaned in {".", ".."}:
        raise DocumentValidationError("Invalid document ID")
    return cleaned[:200]
