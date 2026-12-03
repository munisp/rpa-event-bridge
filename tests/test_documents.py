from __future__ import annotations

from pathlib import Path

import pytest
from reportlab.pdfgen import canvas

from legacy_bridge.bus import InMemoryEventBus
from legacy_bridge.config import (
    DoclingConfig,
    DocumentTriggerConfig,
    DocumentsConfig,
    PaddleOCRConfig,
    ProcessingConfig,
    VLMConfig,
)
from legacy_bridge.documents.fetcher import DocumentFetcher
from legacy_bridge.documents.pipeline import (
    DocumentPipeline,
    DocumentValidationError,
    ExtractionOutput,
)
from legacy_bridge.documents.worker import DocumentWorker
from legacy_bridge.models import BridgeEvent
from legacy_bridge.store import InMemoryStateStore


def pdf(path: Path, text: str = "Invoice 1001 Total 250.00") -> Path:
    writer = canvas.Canvas(str(path))
    writer.drawString(72, 720, text)
    writer.save()
    return path


class StaticExtractor:
    def __init__(self, output: ExtractionOutput):
        self.output = output
        self.calls = 0

    async def extract(self, path: Path) -> ExtractionOutput:
        self.calls += 1
        return self.output


class StaticVLM:
    def __init__(self, confidence: float = 0.95):
        self.calls = 0
        self.confidence = confidence

    async def extract(self, path: Path, text: str) -> ExtractionOutput:
        self.calls += 1
        return ExtractionOutput(
            engine="vlm", text=text, confidence=self.confidence,
            fields={"invoice_number": "1001", "total": 250.0},
            structured={"summary": "Invoice 1001 for 250.00"}, review_required=False,
        )


def config(tmp_path: Path, **overrides) -> DocumentsConfig:
    values = dict(
        input_dir=str(tmp_path / "input"), output_dir=str(tmp_path / "output"),
        min_text_chars=20, low_confidence_threshold=0.85,
        docling=DoclingConfig(enabled=True), paddleocr=PaddleOCRConfig(enabled=True),
        vlm=VLMConfig(mode="fallback"),
    )
    values.update(overrides)
    return DocumentsConfig(**values)


async def test_digital_pdf_uses_docling_without_ocr_or_vlm(tmp_path):
    docling = StaticExtractor(ExtractionOutput(
        engine="docling", text="A sufficiently complete digital document with structured content.",
        markdown="# Digital document", confidence=0.97,
    ))
    paddle, vlm = StaticExtractor(ExtractionOutput(engine="paddleocr")), StaticVLM()
    pipeline = DocumentPipeline(config(tmp_path), docling, paddle, vlm)
    result, output_path = await pipeline.analyze("DOC-1", pdf(tmp_path / "digital.pdf"))
    assert result.engines == ["docling"]
    assert not result.review_required
    assert docling.calls == 1 and paddle.calls == 0 and vlm.calls == 0
    assert output_path.is_file()


async def test_scanned_pdf_uses_paddleocr_and_skips_vlm_when_confident(tmp_path):
    docling = StaticExtractor(ExtractionOutput(engine="docling", confidence=0, review_required=True))
    paddle = StaticExtractor(ExtractionOutput(
        engine="paddleocr", text="Recovered invoice text with enough reliable content.",
        confidence=0.96, review_required=False,
    ))
    vlm = StaticVLM()
    pipeline = DocumentPipeline(config(tmp_path), docling, paddle, vlm)
    result, _ = await pipeline.analyze("DOC-2", pdf(tmp_path / "scan.pdf", " "))
    assert result.engines == ["docling", "paddleocr"]
    assert paddle.calls == 1 and vlm.calls == 0
    assert not result.review_required


async def test_low_confidence_uses_vlm_and_returns_structured_fields(tmp_path):
    docling = StaticExtractor(ExtractionOutput(engine="docling", confidence=0, review_required=True))
    paddle = StaticExtractor(ExtractionOutput(
        engine="paddleocr", text="unclear", confidence=0.42, review_required=True,
    ))
    vlm = StaticVLM()
    pipeline = DocumentPipeline(config(tmp_path), docling, paddle, vlm)
    result, _ = await pipeline.analyze("DOC-3", pdf(tmp_path / "low-confidence.pdf", " "))
    assert result.engines == ["docling", "paddleocr", "vlm"]
    assert result.fields["invoice_number"] == "1001"
    assert result.confidence == 0.95
    assert not result.review_required


async def test_document_worker_publishes_bounded_result_and_deduplicates(tmp_path):
    document = pdf(tmp_path / "worker.pdf")
    docling = StaticExtractor(ExtractionOutput(
        engine="docling", text="Document text that is sufficiently long for the digital route.",
        fields={"customer": "Example"}, confidence=0.97,
    ))
    pipeline = DocumentPipeline(
        config(tmp_path), docling, StaticExtractor(ExtractionOutput(engine="paddleocr")), StaticVLM()
    )
    documents = config(tmp_path)
    fetcher = DocumentFetcher(documents)
    worker = DocumentWorker(
        documents, InMemoryStateStore(), InMemoryEventBus(), ProcessingConfig(),
        pipeline=pipeline, fetcher=fetcher,
    )
    trigger = DocumentTriggerConfig(source="custom_app")
    event = BridgeEvent(
        event_id="upload-1", event_type="document.uploaded", origin="custom_app",
        source_record_id="C-1", source_version="1",
        payload={"document_id": "DOC-9", "document_path": document.name},
    )
    # Place the file under the confined input directory.
    document.rename(Path(documents.input_dir) / document.name)
    first = await worker.process(trigger, event)
    second = await worker.process(trigger, event)
    assert first.action == second.action == "ack"
    assert docling.calls == 1
    queue = worker.bus.queues["legacy.bridge.events.custom_app.document.analyzed"]
    result = queue.get_nowait()
    assert result.payload["document_id"] == "DOC-9"
    assert result.payload["fields"] == {"customer": "Example"}
    assert result.correlation_id == event.correlation_id


async def test_invalid_pdf_is_permanent_dead_letter(tmp_path):
    documents = config(tmp_path)
    bad = Path(documents.input_dir) / "bad.pdf"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"not a pdf")
    worker = DocumentWorker(
        documents, InMemoryStateStore(), InMemoryEventBus(), ProcessingConfig(),
        pipeline=DocumentPipeline(documents, StaticExtractor(ExtractionOutput(engine="docling"))),
    )
    trigger = DocumentTriggerConfig(source="custom_app")
    event = BridgeEvent(
        event_id="bad-upload", event_type="document.uploaded", origin="custom_app",
        source_record_id="C-1", source_version="1",
        payload={"document_path": bad.name},
    )
    outcome = await worker.process(trigger, event)
    assert outcome.action == "dead_letter"
    assert len(worker.bus.dead_letters) == 1


async def test_authenticated_download_rejects_non_allowlisted_host(tmp_path):
    documents = config(tmp_path)
    from legacy_bridge.config import DocumentSourceConfig
    documents.sources["custom_app"] = DocumentSourceConfig(allowed_hosts=["legacy.example.com"])
    fetcher = DocumentFetcher(documents)
    event = BridgeEvent(
        event_type="document.uploaded", origin="custom_app", source_record_id="C-1",
        source_version="1", payload={"document_url": "https://attacker.example/file.pdf"},
    )
    with pytest.raises(DocumentValidationError, match="not allowlisted"):
        await fetcher.locate(event)


async def test_document_trigger_is_published_even_without_a_normal_sync_route():
    from legacy_bridge.adapters.simulated import SimulatedAdapter
    from legacy_bridge.engine import SourcePublisher

    source = SimulatedAdapter("custom_app", "document.uploaded")
    source.external_upsert("DOC-100", {"document_path": "100.pdf"}, "1")
    bus = InMemoryEventBus()
    publisher = SourcePublisher(
        {"custom_app": source}, [], InMemoryStateStore(), bus, ProcessingConfig(),
        accepted_events={("custom_app", "document.uploaded")},
    )
    assert await publisher.poll_once("custom_app") == 1
    event = bus.queues["legacy.bridge.events.custom_app.document.uploaded"].get_nowait()
    assert event.event_type == "document.uploaded"
