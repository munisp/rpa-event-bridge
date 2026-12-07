from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from reportlab.pdfgen import canvas

from legacy_bridge.api import create_api
from legacy_bridge.config import AppConfig, DoclingConfig, DocumentsConfig, PaddleOCRConfig, ProcessingConfig, VLMConfig
from legacy_bridge.control_models import (
    DocumentCandidate, DocumentMappingProfile, DocumentReview, DocumentSchema,
)
from legacy_bridge.control_store import InMemoryControlStore
from legacy_bridge.documents.ingestion import DocumentPreparer
from legacy_bridge.documents.intelligence import resolve_canonical, validate_canonical_values
from legacy_bridge.documents.pipeline import DocumentAnalysisResult, DocumentPipeline, ExtractionOutput
from legacy_bridge.documents.repository import DocumentRepository
from legacy_bridge.models import BridgeEvent
from legacy_bridge.runtime import BridgeRuntime


def make_pdf(path: Path, lines: list[str] = ["Invoice Number: INV-1001", "Amount Due: $1,250.50"]) -> Path:
    writer = canvas.Canvas(str(path))
    for line in lines:
        text = writer.beginText(72, 720)
        for part in line.splitlines() or [""]:
            text.textLine(part)
        writer.drawText(text)
        writer.showPage()
    if not lines:
        writer.showPage()
    writer.save()
    return path


def make_docx(path: Path, body: str, image: bool = False) -> Path:
    content_types = """<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/></Types>"""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("word/document.xml", body)
        if image:
            archive.writestr("word/media/scan.png", b"\x89PNG\r\n\x1a\nfixture")
    return path


def invoice_schema(**values) -> DocumentSchema:
    return DocumentSchema.model_validate({
        "schema_id": "invoice-schema", "name": "Invoice", "document_type": "invoice",
        "fields": [
            {"name": "invoice_number", "aliases": ["Invoice Number", "Invoice No"], "required": True},
            {"name": "customer_name", "aliases": ["Customer Name"], "required": True},
            {"name": "total", "aliases": ["Amount Due"], "data_type": "number", "required": True},
        ], **values,
    })


def document_config(tmp_path: Path, **overrides) -> DocumentsConfig:
    values = {
        "input_dir": str(tmp_path / "input"), "output_dir": str(tmp_path / "output"),
        "repository_dir": str(tmp_path / "repository"), "min_text_chars": 10,
        "docling": DoclingConfig(enabled=False), "paddleocr": PaddleOCRConfig(enabled=False),
        "vlm": VLMConfig(mode="disabled"),
    }
    values.update(overrides)
    return DocumentsConfig(**values)


def runtime_config(tmp_path: Path) -> AppConfig:
    return AppConfig.model_validate({
        "bus": {"mode": "memory"}, "store": {"mode": "memory"},
        "api": {"enabled": False, "max_request_bytes": 8 * 1024 * 1024},
        "documents": {
            "enabled": True, "triggers": [{"source": "custom_app"}],
            "input_dir": str(tmp_path / "input"), "output_dir": str(tmp_path / "output"),
            "repository_dir": str(tmp_path / "repository"),
            "docling": {"enabled": False}, "paddleocr": {"enabled": False}, "vlm": {"mode": "disabled"},
        },
        "routes": [
            {"name": "documents", "event_type": "document.analyzed", "source": "custom_app", "target": "salesforce", "operation": "upsert"},
        ],
        "sources": {"custom_app": {"mode": "simulated"}, "salesforce": {"mode": "simulated"}},
        "targets": {"custom_app": {"mode": "simulated"}, "salesforce": {"mode": "simulated"}},
    })


class StaticExtractor:
    def __init__(self, output: ExtractionOutput):
        self.output = output
        self.pages: list[list[int]] = []
        self.images: list[list[Path]] = []

    async def extract(self, path: Path) -> ExtractionOutput:
        return self.output

    async def extract_pages(self, path: Path, pages: list[int]) -> ExtractionOutput:
        self.pages.append(pages)
        return self.output

    async def extract_images(self, paths: list[Path]) -> ExtractionOutput:
        self.images.append(paths)
        return self.output


async def test_docx_native_paragraphs_tables_aliases_and_case_preservation(tmp_path):
    body = """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
      <w:p><w:r><w:t>Invoice No: INV-2048</w:t></w:r></w:p>
      <w:p><w:r><w:t>Customer Name: Acme Capital Ltd</w:t></w:r></w:p>
      <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Amount Due</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>$1,250.50</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
    </w:body></w:document>"""
    path = make_docx(tmp_path / "invoice.docx", body)
    result, _ = await DocumentPipeline(document_config(tmp_path)).analyze(
        "DOCX-1", path, schema=invoice_schema(), client_id="client-a", document_type="invoice",
    )
    assert result.source_format == "docx"
    assert result.fields == {"invoice_number": "INV-2048", "customer_name": "Acme Capital Ltd", "total": 1250.5}
    assert result.structured["tables"][0][0][0] == "Amount Due"
    assert not result.review_required
    assert result.field_evidence["total"].evidence["source_label"] == "amount due"


async def test_docx_embedded_image_ocr_contributes_canonical_evidence(tmp_path):
    body = """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
      <w:p><w:r><w:t>Invoice No: INV-77</w:t></w:r></w:p><w:p><w:r><w:t>Customer Name: North &amp; Co</w:t></w:r></w:p>
    </w:body></w:document>"""
    path = make_docx(tmp_path / "embedded.docx", body, image=True)
    ocr = StaticExtractor(ExtractionOutput(
        engine="paddleocr_images", text="Amount Due: 90.25", confidence=0.96,
        structured={"lines": [{"text": "Amount Due: 90.25", "page": 1, "confidence": 0.96, "bounding_box": [1, 2, 3, 4]}]},
    ))
    config = document_config(tmp_path, paddleocr=PaddleOCRConfig(enabled=True))
    result, _ = await DocumentPipeline(config, paddleocr=ocr).analyze("DOCX-2", path, schema=invoice_schema())
    assert result.fields["total"] == 90.25
    assert len(ocr.images) == 1 and len(ocr.images[0]) == 1
    assert result.field_evidence["total"].evidence["page"] == 1


async def test_mixed_pdf_renders_only_pages_requiring_ocr(tmp_path):
    path = make_pdf(tmp_path / "mixed.pdf", ["Invoice Number: INV-9\nCustomer Name: Example Client", ""])
    ocr = StaticExtractor(ExtractionOutput(
        engine="paddleocr", text="Amount Due: 42.00", confidence=0.97,
        structured={"lines": [{"text": "Amount Due: 42.00", "page": 2, "confidence": 0.97}]},
    ))
    config = document_config(tmp_path, paddleocr=PaddleOCRConfig(enabled=True), min_page_text_chars=20)
    result, _ = await DocumentPipeline(config, paddleocr=ocr).analyze("MIXED-1", path, schema=invoice_schema())
    assert ocr.pages == [[2]]
    assert result.fields["total"] == 42.0
    assert result.field_evidence["total"].evidence["page"] == 2


def test_repository_deduplicates_confines_and_sets_owner_permissions(tmp_path):
    repository = DocumentRepository(document_config(tmp_path, max_file_bytes=1024))
    reference, path = repository.put(b"same-document")
    assert repository.put(b"same-document") == (reference, path)
    assert reference == hashlib.sha256(b"same-document").hexdigest()
    assert repository.path(reference) == path
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match="Invalid document reference"):
        repository.path("../secret")
    with pytest.raises(ValueError, match="exceeds"):
        repository.put(b"x" * 1025)


def test_validation_checks_required_types_dates_and_arithmetic():
    schema = DocumentSchema.model_validate({
        "schema_id": "policy", "name": "Policy", "document_type": "policy",
        "fields": [
            {"name": "start", "data_type": "date", "required": True},
            {"name": "end", "data_type": "date", "required": True},
            {"name": "net", "data_type": "number", "required": True},
            {"name": "tax", "data_type": "number", "required": True},
            {"name": "gross", "data_type": "number", "required": True},
            {"name": "email", "data_type": "email"},
        ],
        "cross_field_rules": [
            {"kind": "date_order", "fields": ["start", "end"]},
            {"kind": "sum_equals", "fields": ["net", "tax"], "target": "gross"},
        ],
    })
    values, issues = validate_canonical_values({
        "start": "2026-02-01", "end": "2025-12-01", "net": "100", "tax": "20", "gross": "125", "email": "invalid",
    }, schema, None)
    assert values["net"] == 100.0
    assert {item.code for item in issues} == {"DATE_ORDER", "SUM_MISMATCH", "TYPE_ERROR"}
    with pytest.raises(ValueError, match="Unknown canonical fields"):
        validate_canonical_values({"unexpected": "value"}, schema, None)


def test_shipped_document_policy_examples_are_valid():
    examples = Path(__file__).resolve().parents[1] / "examples"
    schema = DocumentSchema.model_validate(json.loads((examples / "document_schema.json").read_text()))
    profile = DocumentMappingProfile.model_validate(json.loads((examples / "document_profile.json").read_text()))
    assert schema.document_type == profile.document_type == "invoice"
    canonical_names = {field.name for field in schema.fields}
    assert set(profile.aliases) <= canonical_names
    assert set(profile.required_fields) <= canonical_names
    assert all(set(example.fields) <= canonical_names for example in profile.examples)


def test_unknown_semantic_keys_are_not_guessed_into_canonical_fields():
    output = ExtractionOutput(
        engine="vlm", fields={"Vendor Ref": "INV-1", "Mystery": "do-not-map"}, confidence=0.9,
        candidates=[DocumentCandidate(source_label="fake", canonical_field="not_in_schema", value="bad")],
    )
    profile = DocumentMappingProfile(
        profile_id="p", client_id="client", document_type="invoice",
        aliases={"invoice_number": ["Vendor Ref"]},
    )
    resolution = resolve_canonical([output], invoice_schema(), profile, [], 0.85)
    assert resolution.fields["invoice_number"] == "INV-1"
    assert "not_in_schema" not in resolution.fields
    assert set(resolution.unmapped_labels) == {"Mystery", "fake"}
    assert any(item.code == "REQUIRED" for item in resolution.issues)


@pytest.fixture
async def document_runtime(tmp_path):
    runtime = BridgeRuntime(runtime_config(tmp_path))
    await runtime.start(enable_health=False)
    yield runtime
    await runtime.close()


async def test_policy_activation_separation_active_resolution_and_alias_draft(document_runtime):
    control = document_runtime.control_plane
    schema = await control.save_document_schema("developer", **invoice_schema().model_dump(exclude={"status", "created_by", "approved_by"}))
    with pytest.raises(ValueError, match="different approver"):
        await control.activate_document_schema(schema.schema_id, "developer")
    active = await control.activate_document_schema(schema.schema_id, "approver")
    await control.save_document_schema(
        "developer", **invoice_schema(version=2).model_dump(exclude={"status", "created_by", "approved_by"}),
    )
    event = BridgeEvent(
        event_id="policy-event", event_type="document.uploaded", origin="custom_app",
        source_record_id="C-1", source_version="1",
        payload={"schema_id": schema.schema_id, "document_type": "invoice", "client_id": "client-a"},
    )
    resolved, _ = await control.resolve_document_policy(event)
    assert resolved.version == active.version == 1
    profile = await control.save_document_profile(
        "developer", profile_id="client-invoice", client_id="client-a", document_type="invoice",
        aliases={"invoice_number": ["Client Reference"]},
    )
    await control.activate_document_profile(profile.profile_id, "approver")
    await control.begin_document_job(event, document_id="REVIEW-1", attempts=1)
    review = DocumentReview(
        review_id="canonical-review", document_id="REVIEW-1", event_id=event.event_id,
        route="document.analyzed", source="custom_app", source_record_id="C-1",
        correlation_id=event.correlation_id, client_id="client-a", document_type="invoice",
        schema_id=schema.schema_id, schema_version=1, profile_id=profile.profile_id,
        profile_version=1, fields={"invoice_number": "INV-1", "customer_name": "Client", "total": "wrong"},
    )
    await control.put("document_review", review.review_id, review)
    with pytest.raises(ValueError, match="validation errors"):
        await control.approve_document(review.review_id, "reviewer", publish=False)
    corrected = await control.correct_document(
        review.review_id, "reviewer", {"total": "1250.50"},
        {"total": ["Client Amount Payable"]},
    )
    assert corrected.fields["total"] == "wrong" and corrected.corrected_fields["total"] == "1250.50"
    approved = await control.approve_document(review.review_id, "reviewer", publish=False)
    assert approved.mapping_draft_id.endswith(":v2")
    draft = await control.get_document_profile(profile.profile_id, 2)
    assert draft.status == "draft"
    assert "Client Amount Payable" in draft.aliases["total"]
    assert "Client Reference" in draft.aliases["invoice_number"]
    activated = await control.activate_document_profile(profile.profile_id, "second-approver", 2)
    assert activated.status == "active" and activated.approved_by == "second-approver"
    job = await control.get("document_job", control._document_job_id(event.event_id), __import__("legacy_bridge.control_models", fromlist=["DocumentIntelligenceJob"]).DocumentIntelligenceJob)
    assert job.status == "completed" and job.review_id == review.review_id


async def test_worker_records_completed_job_and_emits_reference_without_text(document_runtime, tmp_path):
    path = make_pdf(tmp_path / "worker.pdf", ["Invoice Number: INV-WORKER", "Customer Name: Worker Client", "Amount Due: 10.00"])
    input_path = Path(document_runtime.config.documents.input_dir) / "worker.pdf"
    input_path.parent.mkdir(parents=True, exist_ok=True)
    input_path.write_bytes(path.read_bytes())
    event = BridgeEvent(
        event_id="worker-job", event_type="document.uploaded", origin="custom_app",
        source_record_id="C-W", source_version="1",
        payload={"document_id": "WORKER-1", "document_path": input_path.name, "client_id": "client-a"},
    )
    outcome = await document_runtime.document_worker.process(document_runtime.config.documents.triggers[0], event)
    assert outcome.action == "ack"
    jobs = await document_runtime.control_plane.list_document_jobs()
    assert len(jobs) == 1 and jobs[0].status == "completed" and jobs[0].document_ref
    result = document_runtime.bus.queues["legacy.bridge.events.custom_app.document.analyzed"].get_nowait()
    assert result.payload["document_ref"] == jobs[0].document_ref
    assert "text_preview" not in result.payload and "content_base64" not in result.payload
    assert document_runtime.control_plane.document_repository.path(result.payload["document_ref"]).is_file()


async def test_review_required_job_never_publishes_result_before_approval(document_runtime, tmp_path):
    path = make_pdf(tmp_path / "review.pdf", ["Insufficient text"])
    input_path = Path(document_runtime.config.documents.input_dir) / "review.pdf"
    input_path.write_bytes(path.read_bytes())
    config = document_runtime.config.documents.model_copy(deep=True)
    config.docling.enabled = True
    low = StaticExtractor(ExtractionOutput(engine="docling", text="unclear", confidence=0.2, review_required=True))
    from legacy_bridge.documents.worker import DocumentWorker
    worker = DocumentWorker(
        config, document_runtime.store, document_runtime.bus, document_runtime.config.processing,
        pipeline=DocumentPipeline(config, docling=low), review_sink=document_runtime.control_plane,
    )
    event = BridgeEvent(
        event_id="review-job", event_type="document.uploaded", origin="custom_app",
        source_record_id="C-R", source_version="1", payload={"document_path": input_path.name},
    )
    outcome = await worker.process(document_runtime.config.documents.triggers[0], event)
    assert outcome.action == "ack"
    reviews = await document_runtime.control_plane.scan_documents()
    assert len(reviews) == 1 and reviews[0].status == "pending"
    jobs = await document_runtime.control_plane.list_document_jobs()
    assert jobs[0].status == "review_required" and jobs[0].review_id == reviews[0].review_id
    assert document_runtime.bus.queues["legacy.bridge.events.custom_app.document.analyzed"].empty()


async def test_per_client_concurrency_is_enforced(document_runtime, tmp_path):
    active = 0
    maximum = 0

    class ConcurrentPipeline(DocumentPipeline):
        async def analyze(self, document_id, path, *, client_id="", **kwargs):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(0.03)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            result = DocumentAnalysisResult(
                document_id=document_id, sha256=digest, document_ref=digest, page_count=1,
                engines=["fake"], text="", markdown="", structured={}, fields={}, confidence=1,
                review_required=False, analyzed_at="2026-01-01T00:00:00+00:00", client_id=client_id,
            )
            active -= 1
            return result, self._persist_result(result)

    config = document_runtime.config.documents.model_copy(update={"worker_concurrency": 2, "per_client_concurrency": 1})
    from legacy_bridge.documents.worker import DocumentWorker
    worker = DocumentWorker(
        config, document_runtime.store, document_runtime.bus, ProcessingConfig(),
        pipeline=ConcurrentPipeline(config), review_sink=document_runtime.control_plane,
    )
    events = []
    for index in range(2):
        path = make_pdf(tmp_path / f"concurrent-{index}.pdf", [f"Document {index} with sufficient text"])
        input_path = Path(config.input_dir) / path.name
        input_path.write_bytes(path.read_bytes())
        events.append(BridgeEvent(
            event_id=f"concurrent-{index}", event_type="document.uploaded", origin="custom_app",
            source_record_id=f"C-{index}", source_version="1",
            payload={"document_path": input_path.name, "client_id": "one-client"},
        ))
    outcomes = await asyncio.gather(*(worker.process(document_runtime.config.documents.triggers[0], event) for event in events))
    assert [item.action for item in outcomes] == ["ack", "ack"]
    assert maximum == 1


async def test_doc_conversion_and_lazy_docx_rendering_are_isolated(tmp_path, monkeypatch):
    converted_pdf = make_pdf(tmp_path / "converted-source.pdf", ["Converted Word text with sufficient content"]).read_bytes()
    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        output = Path(command[command.index("--outdir") + 1]) / f"{Path(command[-1]).stem}.pdf"
        output.write_bytes(converted_pdf)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("legacy_bridge.documents.ingestion.shutil.which", lambda value: "/usr/bin/libreoffice")
    monkeypatch.setattr("legacy_bridge.documents.ingestion.subprocess.run", fake_run)
    doc = tmp_path / "legacy.doc"
    doc.write_bytes(bytes.fromhex("D0CF11E0A1B11AE1") + b"OLE fixture")
    result, _ = await DocumentPipeline(document_config(tmp_path)).analyze("DOC-1", doc)
    assert result.source_format == "doc" and result.page_count == 1
    assert Path(result.preview_path).is_file()
    assert "--headless" in commands[0] and all("shell" not in str(part) for part in commands[0])

    class VLM:
        calls = 0
        async def extract(self, path, text, **kwargs):
            self.calls += 1
            assert path.suffix == ".pdf"
            return ExtractionOutput(engine="vlm", text=text, fields={"source": "word"}, confidence=0.95, review_required=False)

    body = """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Word layout requiring semantic review</w:t></w:r></w:p></w:body></w:document>"""
    docx = make_docx(tmp_path / "layout.docx", body)
    vlm = VLM()
    config = document_config(tmp_path, vlm=VLMConfig(mode="always"))
    rendered, _ = await DocumentPipeline(config, vlm=vlm).analyze("DOCX-RENDER", docx)
    assert vlm.calls == 1 and Path(rendered.preview_path).is_file()
    assert rendered.source_format == "docx" and rendered.fields == {"source": "word"}


async def test_api_intake_policy_secure_content_and_async_sdk(document_runtime, tmp_path):
    from legacy_bridge.sdk import AsyncLegacyBridgeClient
    api_key = "document-test-key"
    app = create_api(document_runtime, api_key=api_key)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://bridge.test", headers={"X-API-Key": api_key}) as client:
        schema_body = invoice_schema().model_dump(mode="json")
        schema_body["created_by"] = "developer"
        created = await client.post("/api/v1/control/documents/schemas", json=schema_body)
        assert created.status_code == 200, created.text
        assert created.json()["status"] == "draft"
        denied = await client.post("/api/v1/control/documents/schemas/invoice-schema/activate", json={"actor": "developer"})
        assert denied.status_code == 409
        activated = await client.post("/api/v1/control/documents/schemas/invoice-schema/activate", json={"actor": "approver"})
        assert activated.json()["status"] == "active"
        document = make_pdf(tmp_path / "api.pdf", ["API document with native text"])
        intake = await client.post("/api/v1/control/documents/intake", json={
            "record_id": "C-API", "event_id": "api-upload", "document_id": "API-1",
            "content_base64": base64.b64encode(document.read_bytes()).decode("ascii"),
        })
        assert intake.status_code == 200, intake.text
        assert intake.json()["status"] == "queued"
        triggers = await client.get("/api/v1/control/documents/triggers")
        assert triggers.json()["items"] == [{"source": "custom_app", "event_type": "document.uploaded",
                                             "result_event_type": "document.analyzed", "defaults": {}}]
        # any registered platform name passes validation; one without a trigger is refused by the server
        untriggered = await client.post("/api/v1/control/documents/intake", json={
            "source": "supplier_invoices", "record_id": "C-NT", "event_id": "no-trigger",
            "content_base64": base64.b64encode(document.read_bytes()).decode("ascii"),
        })
        assert untriggered.status_code != 200 and "No enabled document trigger" in untriggered.text
        bad_name = await client.post("/api/v1/control/documents/intake", json={
            "source": "Not A Name", "record_id": "C-BAD", "content_base64": "eA==",
        })
        assert bad_name.status_code == 422
        queued = document_runtime.bus.queues["legacy.bridge.events.custom_app.document.uploaded"].get_nowait()
        assert set(queued.payload) == {"document_id", "document_ref"}
        assert b"content_base64" not in queued.to_bytes()
        jobs = await client.get("/api/v1/control/documents/jobs")
        assert jobs.json()["items"][0]["job_id"] == intake.json()["job_id"]
        review = DocumentReview(
            review_id="secure-content", document_id="API-1", document_ref=queued.payload["document_ref"],
        )
        await document_runtime.control_plane.put("document_review", review.review_id, review)
        content = await client.get("/api/v1/control/documents/secure-content/content")
        assert content.status_code == 200 and content.content == document.read_bytes()
        assert content.headers["cache-control"] == "no-store"
    async with httpx.AsyncClient(transport=transport, base_url="http://bridge.test") as anonymous:
        assert (await anonymous.get("/api/v1/control/documents/secure-content/content")).status_code == 401

    sdk = AsyncLegacyBridgeClient("http://bridge.test", api_key)
    await sdk.client.aclose()
    sdk.client = httpx.AsyncClient(transport=transport, base_url="http://bridge.test", headers={"X-API-Key": api_key})
    async with sdk:
        submitted = await sdk.submit_document(document, "C-SDK", event_id="sdk-upload", document_id="SDK-1")
        assert submitted["status"] == "queued"
        assert (await sdk.get_document_job(submitted["job_id"]))["event_id"] == "sdk-upload"
        assert (await sdk.list_document_schemas())["items"]
        assert await sdk.document_content("secure-content") == document.read_bytes()


def test_sync_sdk_submits_base64_without_putting_bytes_in_event_fields(tmp_path):
    from legacy_bridge.sdk import LegacyBridgeClient
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request):
        requests.append(request)
        if request.url.path.endswith("/documents/intake"):
            return httpx.Response(200, json={"job_id": "sync-job", "status": "queued"})
        if request.url.path.endswith("/content"):
            return httpx.Response(200, content=b"document")
        return httpx.Response(200, json={"items": []})

    sdk = LegacyBridgeClient("http://bridge.test", "key")
    sdk.client.close()
    sdk.client = httpx.Client(base_url="http://bridge.test", transport=httpx.MockTransport(handler), headers={"X-API-Key": "key"})
    document = make_pdf(tmp_path / "sync.pdf", ["Sync SDK document"])
    with sdk:
        assert sdk.submit_document(document, "C-SYNC")["job_id"] == "sync-job"
        assert sdk.list_document_jobs()["items"] == []
        assert sdk.document_content("review") == b"document"
    import json
    body = json.loads(requests[0].content)
    assert base64.b64decode(body["content_base64"]) == document.read_bytes()
    assert body["document_ref"] == "" and "document_bytes" not in body


async def test_admin_self_approval_only_when_switched_on(document_runtime):
    control = document_runtime.control_plane
    schema = await control.save_document_schema("owner", **invoice_schema().model_dump(exclude={"status", "created_by", "approved_by"}))
    # off by default: even an admin needs a second person
    with pytest.raises(ValueError, match="different approver"):
        await control.activate_document_schema(schema.schema_id, "owner", admin=True)
    document_runtime.config.documents.admin_self_approval = True
    # a non-admin still cannot approve their own draft
    with pytest.raises(ValueError, match="different approver"):
        await control.activate_document_schema(schema.schema_id, "owner", admin=False)
    active = await control.activate_document_schema(schema.schema_id, "owner", admin=True)
    assert active.status == "active" and active.approved_by == "owner"
    profile = await control.save_document_profile(
        "owner", profile_id="self-approved", client_id="client-a", document_type="invoice",
        aliases={"invoice_number": ["Client Reference"]},
    )
    assert (await control.activate_document_profile(profile.profile_id, "owner", admin=True)).status == "active"
