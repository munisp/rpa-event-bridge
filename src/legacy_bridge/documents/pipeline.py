from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import shutil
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
from ..control_models import (
    DocumentCandidate, DocumentFieldValue, DocumentMappingProfile,
    DocumentSchema, DocumentValidationIssue,
)
from ..models import BridgeEvent, utc_now
from ..telemetry import trace_attributes, traced_async
from .base import DocumentTriggerLike
from .ingestion import DocumentInputError, DocumentPreparer, PreparedDocument
from .intelligence import resolve_canonical


class DocumentValidationError(ValueError):
    """Unsafe or unsupported input; retries cannot repair it."""


class ExtractionOutput(BaseModel):
    engine: str
    text: str = ""
    markdown: str = ""
    structured: dict[str, Any] = Field(default_factory=dict)
    fields: dict[str, Any] = Field(default_factory=dict)
    candidates: list[DocumentCandidate] = Field(default_factory=list)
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
            engine="docling", text=text, markdown=markdown, structured=structured,
            confidence=0.95 if text else 0.0, review_required=not bool(text),
        )


class PaddleOCRExtractor(Extractor):
    def __init__(self, language: str = "en", device: str = "cpu"):
        self.language = language
        self.device = device

    @traced_async("document.paddleocr.extract", "document-intelligence")
    async def extract(self, path: Path) -> ExtractionOutput:
        return await self.extract_pages(path, [])

    async def extract_pages(self, path: Path, pages: list[int]) -> ExtractionOutput:
        trace_attributes(document_language=self.language, document_device=self.device)
        return await asyncio.to_thread(self._ocr_pdf, path, pages)

    async def extract_images(self, paths: list[Path]) -> ExtractionOutput:
        return await asyncio.to_thread(self._ocr_images, paths)

    def _engine(self):
        try:
            from paddleocr import PaddleOCR
        except ImportError as exc:
            raise RuntimeError("PaddleOCR is not installed; install legacy-event-bridge[documents]") from exc
        return PaddleOCR(
            lang=self.language, device=self.device,
            use_doc_orientation_classify=False, use_doc_unwarping=False,
            use_textline_orientation=False,
        )

    @staticmethod
    def _parse(result: Any, page: int, texts: list[str], scores: list[float], lines: list[dict[str, Any]]) -> None:
        raw = result.json
        if callable(raw):
            raw = raw()
        data = raw.get("res", raw) if isinstance(raw, dict) else {}
        page_texts = data.get("rec_texts", [])
        page_scores = data.get("rec_scores", [])
        boxes = data.get("rec_polys", data.get("rec_boxes", []))
        for index, value in enumerate(page_texts):
            score = float(page_scores[index]) if index < len(page_scores) else 0.0
            box: list[float] = []
            if index < len(boxes):
                try:
                    box = [float(number) for number in boxes[index].tolist() if isinstance(number, (int, float))][:4]
                except (AttributeError, TypeError, ValueError):
                    box = []
            texts.append(str(value))
            scores.append(score)
            lines.append({"text": str(value), "confidence": score, "page": page, "bounding_box": box})

    def _ocr_pdf(self, path: Path, pages: list[int]) -> ExtractionOutput:
        engine = self._engine()
        texts: list[str] = []
        scores: list[float] = []
        lines: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory(prefix="bridge-ocr-") as directory:
            pdf = pdfium.PdfDocument(str(path))
            try:
                selected = pages or list(range(1, len(pdf) + 1))
                for page_number in selected:
                    if page_number < 1 or page_number > len(pdf):
                        continue
                    image_path = Path(directory) / f"page-{page_number}.png"
                    page = pdf[page_number - 1]
                    try:
                        page.render(scale=2).to_pil().save(image_path, format="PNG")
                    finally:
                        page.close()
                    for result in engine.predict(str(image_path)):
                        self._parse(result, page_number, texts, scores, lines)
            finally:
                pdf.close()
        return self._output(texts, scores, lines)

    def _ocr_images(self, paths: list[Path]) -> ExtractionOutput:
        engine = self._engine()
        texts: list[str] = []
        scores: list[float] = []
        lines: list[dict[str, Any]] = []
        for index, path in enumerate(paths, start=1):
            for result in engine.predict(str(path)):
                self._parse(result, index, texts, scores, lines)
        output = self._output(texts, scores, lines)
        output.engine = "paddleocr_images"
        return output

    @staticmethod
    def _output(texts: list[str], scores: list[float], lines: list[dict[str, Any]]) -> ExtractionOutput:
        text = "\n".join(texts).strip()
        confidence = sum(scores) / len(scores) if scores else 0.0
        return ExtractionOutput(
            engine="paddleocr", text=text, markdown=text, confidence=confidence,
            review_required=not bool(text), structured={"lines": lines},
        )


class VLMResponse(BaseModel):
    fields: dict[str, Any] = Field(default_factory=dict)
    candidates: list[DocumentCandidate] = Field(default_factory=list)
    summary: str = ""
    document_type: str = ""
    confidence: float = Field(default=0.0, ge=0, le=1)
    review_required: bool = True


class VLMExtractor:
    """OpenAI-compatible VLM client constrained to approved canonical schemas."""

    def __init__(self, config):
        self.config = config

    @traced_async("document.vlm.extract", "document-intelligence")
    async def extract(
        self, path: Path, text: str, *, schema: DocumentSchema | None = None,
        profile: DocumentMappingProfile | None = None, document_type: str = "",
    ) -> ExtractionOutput:
        trace_attributes(vlm_model=self.config.model)
        instruction = (
            "Analyze this business document. Return ONLY JSON with keys: fields, candidates, "
            "summary, document_type, confidence (0..1), and review_required. Do not invent values. "
            "Each candidate contains source_label, value, canonical_field, confidence, page, "
            "bounding_box, method, and excerpt. Use page 0 when no fixed page exists. "
        )
        if schema:
            instruction += (
                "Use only canonical_field names from this schema; unknown values must be null or omitted. "
                f"Document type: {schema.document_type}. Schema: {schema.model_dump_json(exclude={'created_at', 'status', 'created_by', 'approved_by'})}. "
            )
        else:
            instruction += "No canonical schema was supplied; return only confident source fields. "
        if profile and profile.examples:
            instruction += f"Approved client examples: {json.dumps([item.model_dump() for item in profile.examples])}. "
        content: list[dict[str, Any]] = [{
            "type": "text", "text": f"{instruction}\nExtracted text:\n{text[:50000]}",
        }]
        for image in await asyncio.to_thread(self._page_images, path, self.config.max_images):
            content.append({"type": "image_url", "image_url": {"url": image}})
        headers = {}
        api_key = os.environ.get(self.config.api_key_env)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        async with httpx.AsyncClient(timeout=self.config.timeout_seconds) as client:
            response = await client.post(
                f"{self.config.base_url.rstrip('/')}/chat/completions", headers=headers,
                json={
                    "model": self.config.model,
                    "messages": [{"role": "user", "content": content}],
                    "temperature": 0, "response_format": {"type": "json_object"},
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
            engine="vlm", text=text, markdown=text, fields=parsed.fields,
            candidates=parsed.candidates, confidence=parsed.confidence,
            review_required=parsed.review_required,
            structured={"summary": parsed.summary, "document_type": parsed.document_type},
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
    document_ref: str = ""
    source_format: str = "pdf"
    media_type: str = "application/pdf"
    client_id: str = ""
    document_type: str = ""
    schema_id: str = ""
    schema_version: int = 0
    profile_id: str = ""
    profile_version: int = 0
    field_evidence: dict[str, DocumentFieldValue] = Field(default_factory=dict)
    validation_issues: list[DocumentValidationIssue] = Field(default_factory=list)
    review_fields: list[str] = Field(default_factory=list)
    unmapped_labels: list[str] = Field(default_factory=list)
    preview_path: str = ""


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
        self.paddleocr = paddleocr or PaddleOCRExtractor(config.paddleocr.language, config.paddleocr.device)
        self.vlm = vlm or VLMExtractor(config.vlm)
        self.preparer = DocumentPreparer(config)
        self.native_slots = asyncio.Semaphore(config.native_concurrency)
        self.ocr_slots = asyncio.Semaphore(config.ocr_concurrency)
        self.vlm_slots = asyncio.Semaphore(config.vlm_concurrency)
        self.conversion_slots = asyncio.Semaphore(config.conversion_concurrency)

    def validate(self, path: Path) -> tuple[str, int]:
        try:
            with tempfile.TemporaryDirectory(prefix="bridge-validate-") as directory:
                prepared = self.preparer._prepare(path, Path(directory))
                return prepared.sha256, prepared.page_count
        except DocumentInputError as exc:
            raise DocumentValidationError(str(exc)) from exc

    async def _prepare(self, path: Path, work_dir: Path) -> PreparedDocument:
        try:
            signature = await asyncio.to_thread(self._signature, path)
            # OLE DOC requires LibreOffice during preparation; PDF/DOCX stay in the
            # native pool, and layout conversion remains in its own bounded pool.
            slots = self.conversion_slots if signature == bytes.fromhex("D0CF11E0A1B11AE1") else self.native_slots
            async with slots:
                return await self.preparer.prepare(path, work_dir)
        except DocumentInputError as exc:
            raise DocumentValidationError(str(exc)) from exc

    @staticmethod
    def _signature(path: Path) -> bytes:
        with path.open("rb") as stream:
            return stream.read(8)

    async def _ensure_pdf(self, prepared: PreparedDocument, work_dir: Path) -> Path:
        async with self.conversion_slots:
            try:
                return await self.preparer.ensure_pdf(prepared, work_dir)
            except DocumentInputError as exc:
                raise DocumentValidationError(str(exc)) from exc

    @traced_async("document.pipeline.analyze", "document-intelligence")
    async def analyze(
        self, document_id: str, path: Path, *, schema: DocumentSchema | None = None,
        profile: DocumentMappingProfile | None = None, client_id: str = "",
        document_type: str = "",
    ) -> tuple[DocumentAnalysisResult, Path]:
        trace_attributes(document_id=document_id)
        started = utc_now()
        with tempfile.TemporaryDirectory(prefix="bridge-document-") as directory:
            work_dir = Path(directory)
            prepared = await self._prepare(path, work_dir)
            outputs: list[ExtractionOutput] = []
            if prepared.source_format == "docx":
                outputs.append(ExtractionOutput(
                    engine="docx", text=prepared.direct_text, markdown=prepared.direct_text,
                    structured=prepared.direct_structured, confidence=0.98 if prepared.direct_text else 0.0,
                    review_required=not bool(prepared.direct_text),
                ))
                if prepared.embedded_images and self.config.paddleocr.enabled:
                    extract_images = getattr(self.paddleocr, "extract_images", None)
                    if extract_images is not None:
                        async with self.ocr_slots:
                            outputs.append(await extract_images(prepared.embedded_images))
            else:
                pdf_path = prepared.pdf_path
                assert pdf_path is not None
                if self.config.docling.enabled:
                    async with self.native_slots:
                        outputs.append(await self.docling.extract(pdf_path))
                else:
                    native_text = "\n".join(prepared.page_texts).strip()
                    outputs.append(ExtractionOutput(
                        engine="pypdf", text=native_text, markdown=native_text,
                        confidence=0.96 if native_text else 0.0, review_required=not bool(native_text),
                        structured={"pages": [{"page": index + 1, "text": text} for index, text in enumerate(prepared.page_texts)]},
                    ))
                if prepared.pages_requiring_ocr and self.config.paddleocr.enabled:
                    async with self.ocr_slots:
                        extract_pages = getattr(self.paddleocr, "extract_pages", None)
                        if extract_pages is not None:
                            outputs.append(await extract_pages(pdf_path, prepared.pages_requiring_ocr))
                        else:
                            outputs.append(await self.paddleocr.extract(pdf_path))

            combined_text = "\n".join(output.text for output in outputs if output.text).strip()
            evidence_texts = list(prepared.page_texts) or [combined_text]
            for output in outputs:
                if not output.engine.startswith("paddleocr") or not output.text:
                    continue
                lines = output.structured.get("lines", [])
                pages = {int(item.get("page", 1)) for item in lines} or {1}
                for page_number in pages:
                    while len(evidence_texts) < page_number:
                        evidence_texts.append("")
                    page_text = "\n".join(str(item.get("text", "")) for item in lines if int(item.get("page", 1)) == page_number)
                    evidence_texts[page_number - 1] = "\n".join(filter(None, [evidence_texts[page_number - 1], page_text or output.text]))
            current_confidence = outputs[-1].confidence if outputs else 0.0
            preliminary = None
            if schema:
                preliminary = resolve_canonical(
                    outputs, schema, profile, evidence_texts,
                    self.config.low_confidence_threshold,
                )
            semantic_missing = bool(preliminary and any(
                issue.code in {"REQUIRED", "TYPE_ERROR", "AMBIGUOUS_VALUES"} for issue in preliminary.issues
            ))
            needs_vlm = self.config.vlm.mode == "always" or (
                self.config.vlm.mode == "fallback" and (
                    current_confidence < self.config.low_confidence_threshold
                    or len(combined_text) < self.config.min_text_chars or semantic_missing
                )
            )
            if needs_vlm:
                if self.config.vlm.mode == "disabled":
                    raise RuntimeError("VLM fallback is required by the current confidence policy")
                pdf_path = await self._ensure_pdf(prepared, work_dir)
                async with self.vlm_slots:
                    if schema or profile:
                        outputs.append(await self.vlm.extract(
                            pdf_path, combined_text, schema=schema, profile=profile,
                            document_type=document_type,
                        ))
                    else:
                        outputs.append(await self.vlm.extract(pdf_path, combined_text))

            vlm_output = next((output for output in outputs if output.engine == "vlm"), None)
            resolution = None
            if schema:
                resolution = resolve_canonical(
                    outputs, schema, profile, evidence_texts,
                    self.config.low_confidence_threshold,
                )
                fields = resolution.fields
                confidence = resolution.confidence
                review_required = bool(resolution.issues) or confidence < self.config.low_confidence_threshold
                if outputs and outputs[-1].review_required:
                    review_required = True
            else:
                fields = {}
                for output in outputs:
                    fields.update(output.fields)
                confidence = outputs[-1].confidence if outputs else 0.0
                review_required = (outputs[-1].review_required if outputs else True) or confidence < self.config.low_confidence_threshold

            combined_text = "\n".join(output.text for output in outputs if output.text)
            classified_type = document_type or (
                str(vlm_output.structured.get("document_type", "")) if vlm_output else ""
            )
            result = DocumentAnalysisResult(
                document_id=document_id, sha256=prepared.sha256,
                document_ref=prepared.sha256, page_count=prepared.page_count,
                engines=[output.engine for output in outputs], text=combined_text,
                markdown=next((output.markdown for output in outputs if output.engine == "docling"), combined_text),
                structured=next((output.structured for output in outputs if output.engine in {"docling", "docx"}), {}),
                fields=fields,
                summary=str(vlm_output.structured.get("summary", "")) if vlm_output else "",
                confidence=confidence, review_required=review_required,
                analyzed_at=utc_now().isoformat(), source_format=prepared.source_format,
                media_type=prepared.media_type, client_id=client_id,
                document_type=classified_type or (schema.document_type if schema else ""),
                schema_id=schema.schema_id if schema else "",
                schema_version=schema.version if schema else 0,
                profile_id=profile.profile_id if profile else "",
                profile_version=profile.version if profile else 0,
                field_evidence=resolution.evidence if resolution else {},
                validation_issues=resolution.issues if resolution else [],
                review_fields=resolution.review_fields if resolution else [],
                unmapped_labels=resolution.unmapped_labels if resolution else [],
            )
            if prepared.pdf_path and prepared.source_format in {"doc", "docx"}:
                result.preview_path = str(self._persist_preview(prepared.pdf_path, document_id, prepared.sha256))
            output_path = self._persist_result(result)
            return result, output_path

    def _output_dir(self) -> Path:
        output = Path(self.config.output_dir).resolve()
        output.mkdir(parents=True, exist_ok=True, mode=0o700)
        return output

    def _persist_result(self, result: DocumentAnalysisResult) -> Path:
        output_path = self._output_dir() / f"{safe_id(result.document_id)}-{result.sha256[:16]}.json"
        temporary = output_path.with_name(f".{output_path.name}.{uuid.uuid4()}.tmp")
        try:
            temporary.write_text(result.model_dump_json(indent=2), encoding="utf-8")
            os.chmod(temporary, 0o600)
            os.replace(temporary, output_path)
        finally:
            temporary.unlink(missing_ok=True)
        return output_path

    def _persist_preview(self, source: Path, document_id: str, digest: str) -> Path:
        preview_dir = self._output_dir() / "previews"
        preview_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination = preview_dir / f"{safe_id(document_id)}-{digest[:16]}.pdf"
        temporary = destination.with_name(f".{destination.name}.{uuid.uuid4()}.tmp")
        try:
            shutil.copyfile(source, temporary)
            os.chmod(temporary, 0o600)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return destination

    def result_event(
        self, trigger: DocumentTriggerLike, original: BridgeEvent,
        result: DocumentAnalysisResult, result_path: Path,
    ) -> BridgeEvent:
        event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"document-result:{original.event_id}:{result.sha256}"))
        payload = {
            "document_id": result.document_id, "document_ref": result.document_ref,
            "sha256": result.sha256, "page_count": result.page_count,
            "source_format": result.source_format, "engines": result.engines,
            "client_id": result.client_id, "document_type": result.document_type,
            "schema_id": result.schema_id, "schema_version": result.schema_version,
            "profile_id": result.profile_id, "profile_version": result.profile_version,
            "fields": result.fields,
            "field_evidence": {key: value.model_dump(mode="json") for key, value in result.field_evidence.items()},
            "validation": {
                "status": "review_required" if result.review_required else "passed",
                "issues": [item.model_dump(mode="json") for item in result.validation_issues],
            },
            "summary": result.summary, "confidence": result.confidence,
            "review_required": result.review_required, "result_path": str(result_path),
        }
        if self.config.include_text_preview:
            payload["text_preview"] = result.text[: self.config.max_event_text_chars]
        return BridgeEvent(
            event_id=event_id, event_type=trigger.result_event_type,
            origin=original.origin, source_record_id=original.source_record_id,
            source_version=result.sha256, correlation_id=original.correlation_id,
            payload=payload,
        )


def safe_id(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]", "_", value)
    if not cleaned or cleaned in {".", ".."}:
        raise DocumentValidationError("Invalid document ID")
    return cleaned[:200]
