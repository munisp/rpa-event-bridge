from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any

from .control_models import (
    DocumentFieldValue, DocumentIntelligenceJob, DocumentMappingProfile,
    DocumentReview, DocumentSchema,
)
from .documents.intelligence import validate_canonical_values
from .models import BridgeEvent, utc_now

log = logging.getLogger(__name__)


class DocumentControlMixin:
    """Durable document jobs, versioned policies, review, and secure content access."""

    @staticmethod
    def _document_job_id(event_id: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"document-job:{event_id}"))

    @staticmethod
    def _policy_key(policy_id: str, version: int) -> str:
        return f"{policy_id}:v{version}"

    async def list_document_jobs(self, limit: int = 500) -> list[DocumentIntelligenceJob]:
        return await self.list("document_job", DocumentIntelligenceJob, limit)

    async def submit_document(self, event: BridgeEvent) -> DocumentIntelligenceJob:
        trigger = next((item for item in self.runtime.config.documents.triggers if (
            item.source == event.origin and item.event_type == event.event_type
        )), None)
        if not self.runtime.config.documents.enabled or trigger is None:
            raise ValueError("No enabled document trigger accepts this event")
        forbidden = {"content", "content_base64", "document_bytes"} & set(event.payload)
        if forbidden:
            raise ValueError("Document bytes must be stored before submitting an event")
        reference = str(event.payload.get("document_ref") or "")
        try:
            self.document_repository.path(reference)
        except ValueError as exc:
            raise ValueError("Document intake requires an existing document_ref") from exc
        from .documents.pipeline import safe_id
        document_id = safe_id(str(event.payload.get("document_id") or event.event_id))
        event = event.model_copy(update={"payload": {**event.payload, "document_id": document_id}})
        job_id = self._document_job_id(event.event_id)
        existing = await self.get("document_job", job_id, DocumentIntelligenceJob)
        if existing is not None:
            return existing
        job = DocumentIntelligenceJob(
            job_id=job_id, event_id=event.event_id, document_id=document_id,
            document_ref=reference, client_id=str(event.payload.get("client_id") or ""),
            document_type=str(event.payload.get("document_type") or ""),
            schema_id=str(event.payload.get("schema_id") or ""),
            profile_id=str(event.payload.get("profile_id") or ""), source=event.origin,
            source_record_id=event.source_record_id, correlation_id=event.correlation_id,
        )
        await self.put("document_job", job_id, job, insert_only=True)
        try:
            await self.runtime.bus.publish(event)
        except Exception as exc:
            await self.update_document_job(event.event_id, "failed", error=str(exc)[:2000])
            raise
        await self.audit("document_submitted", "document-intake", job_id, {
            "source": event.origin, "document_type": job.document_type,
        })
        await self.publish("document.queued", platform=event.origin, reference_id=job_id)
        return job

    async def begin_document_job(
        self, event: BridgeEvent, *, document_id: str = "", document_ref: str = "",
        client_id: str = "", document_type: str = "", schema=None, profile=None,
        attempts: int = 1,
    ) -> DocumentIntelligenceJob:
        job_id = self._document_job_id(event.event_id)
        job = await self.get("document_job", job_id, DocumentIntelligenceJob)
        if job is None:
            job = DocumentIntelligenceJob(
                job_id=job_id, event_id=event.event_id,
                document_id=document_id or str(event.payload.get("document_id") or event.event_id)[:200],
                source=event.origin, source_record_id=event.source_record_id,
                correlation_id=event.correlation_id,
            )
        job.status = "processing"
        job.attempts = attempts
        job.error = ""
        job.document_id = document_id or job.document_id
        job.document_ref = document_ref or job.document_ref
        job.client_id = client_id or str(event.payload.get("client_id") or job.client_id)
        job.document_type = document_type or str(event.payload.get("document_type") or job.document_type)
        job.schema_id = schema.schema_id if schema else str(event.payload.get("schema_id") or job.schema_id)
        job.profile_id = profile.profile_id if profile else str(event.payload.get("profile_id") or job.profile_id)
        job.updated_at = utc_now().isoformat()
        job.completed_at = None
        await self.put("document_job", job_id, job)
        return job

    async def update_document_job(
        self, event_id: str, status: str, **changes: Any,
    ) -> DocumentIntelligenceJob | None:
        job_id = self._document_job_id(event_id)
        job = await self.get("document_job", job_id, DocumentIntelligenceJob)
        if job is None:
            return None
        allowed = {
            "error", "result_event_id", "review_id", "result_path", "document_ref",
            "document_id", "client_id", "document_type", "schema_id", "profile_id",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"Unknown document job fields: {sorted(unknown)}")
        for key, value in changes.items():
            setattr(job, key, value)
        job.status = status
        job.updated_at = utc_now().isoformat()
        job.completed_at = job.updated_at if status in {"completed", "dead_letter", "rejected"} else None
        await self.put("document_job", job_id, job)
        return job

    async def save_document_schema(self, actor: str, **values: Any) -> DocumentSchema:
        from .documents.pipeline import safe_id
        values["schema_id"] = safe_id(str(values.get("schema_id") or uuid.uuid4()))
        existing = await self.list("document_schema", DocumentSchema, 5000)
        versions = [item.version for item in existing if item.schema_id == values["schema_id"]]
        values["version"] = int(values.get("version") or (max(versions, default=0) + 1))
        if values["version"] in versions:
            raise ValueError("Document schema version already exists")
        values.update(status="draft", created_by=actor, approved_by="")
        schema = DocumentSchema.model_validate(values)
        await self.put("document_schema", self._policy_key(schema.schema_id, schema.version), schema)
        await self.audit("document_schema_drafted", actor, schema.schema_id, {"version": schema.version})
        return schema

    async def get_document_schema(
        self, schema_id: str, version: int | None = None,
    ) -> DocumentSchema | None:
        items = [item for item in await self.list("document_schema", DocumentSchema, 5000) if item.schema_id == schema_id]
        if version is not None:
            items = [item for item in items if item.version == version]
        return max(items, key=lambda item: item.version) if items else None

    async def activate_document_schema(
        self, schema_id: str, actor: str, version: int | None = None, *, admin: bool = False,
    ) -> DocumentSchema:
        async with self._document_policy_lock:
            schema = await self.get_document_schema(schema_id, version)
            if schema is None or schema.status != "draft":
                raise ValueError("Document schema is not a draft")
            self_approved = bool(actor) and schema.created_by == actor
            if not actor or (self_approved and not (admin and self.runtime.config.documents.admin_self_approval)):
                raise ValueError("Schema activation requires a different approver from its creator")
            items = await self.list("document_schema", DocumentSchema, 5000)
            for item in items:
                if item.schema_id == schema_id and item.status == "active":
                    item.status = "retired"
                    await self.put("document_schema", self._policy_key(item.schema_id, item.version), item)
            schema.status = "active"
            schema.approved_by = actor
            await self.put("document_schema", self._policy_key(schema.schema_id, schema.version), schema)
        await self.audit("document_schema_activated", actor, schema_id, {
            "version": schema.version, "self_approved": self_approved,
        })
        await self.publish("document.schema_activated", reference_id=schema_id, detail=f"v{schema.version}")
        return schema

    async def save_document_profile(self, actor: str, **values: Any) -> DocumentMappingProfile:
        from .documents.pipeline import safe_id
        values["profile_id"] = safe_id(str(values.get("profile_id") or uuid.uuid4()))
        existing = await self.list("document_profile", DocumentMappingProfile, 5000)
        versions = [item.version for item in existing if item.profile_id == values["profile_id"]]
        values["version"] = int(values.get("version") or (max(versions, default=0) + 1))
        if values["version"] in versions:
            raise ValueError("Document mapping profile version already exists")
        values.update(status="draft", created_by=actor, approved_by="")
        profile = DocumentMappingProfile.model_validate(values)
        schemas = [item for item in await self.list("document_schema", DocumentSchema, 5000) if item.document_type == profile.document_type]
        if not schemas:
            raise ValueError("Create a canonical schema for this document type before its client profile")
        known = {field.name for field in max(schemas, key=lambda item: item.version).fields}
        unknown = (set(profile.aliases) | set(profile.required_fields)) - known
        if unknown:
            raise ValueError(f"Profile references unknown canonical fields: {sorted(unknown)}")
        await self.put("document_profile", self._policy_key(profile.profile_id, profile.version), profile)
        await self.audit("document_profile_drafted", actor, profile.profile_id, {"version": profile.version})
        return profile

    async def get_document_profile(
        self, profile_id: str, version: int | None = None,
    ) -> DocumentMappingProfile | None:
        items = [item for item in await self.list("document_profile", DocumentMappingProfile, 5000) if item.profile_id == profile_id]
        if version is not None:
            items = [item for item in items if item.version == version]
        return max(items, key=lambda item: item.version) if items else None

    async def activate_document_profile(
        self, profile_id: str, actor: str, version: int | None = None, *, admin: bool = False,
    ) -> DocumentMappingProfile:
        async with self._document_policy_lock:
            profile = await self.get_document_profile(profile_id, version)
            if profile is None or profile.status != "draft":
                raise ValueError("Document mapping profile is not a draft")
            self_approved = bool(actor) and profile.created_by == actor
            if not actor or (self_approved and not (admin and self.runtime.config.documents.admin_self_approval)):
                raise ValueError("Profile activation requires a different approver from its creator")
            items = await self.list("document_profile", DocumentMappingProfile, 5000)
            for item in items:
                if item.profile_id == profile_id and item.status == "active":
                    item.status = "retired"
                    await self.put("document_profile", self._policy_key(item.profile_id, item.version), item)
            profile.status = "active"
            profile.approved_by = actor
            await self.put("document_profile", self._policy_key(profile.profile_id, profile.version), profile)
        await self.audit("document_profile_activated", actor, profile_id, {
            "version": profile.version, "self_approved": self_approved,
        })
        await self.publish("document.profile_activated", reference_id=profile_id, detail=f"v{profile.version}")
        return profile

    async def resolve_document_policy(
        self, event: BridgeEvent,
    ) -> tuple[DocumentSchema | None, DocumentMappingProfile | None]:
        schema_id = str(event.payload.get("schema_id") or "")
        profile_id = str(event.payload.get("profile_id") or "")
        document_type = str(event.payload.get("document_type") or "")
        client_id = str(event.payload.get("client_id") or "")
        schema_version = event.payload.get("schema_version")
        profile_version = event.payload.get("profile_version")
        schema = profile = None
        if schema_id:
            if schema_version:
                schema = await self.get_document_schema(schema_id, int(schema_version))
            else:
                versions = [item for item in await self.list("document_schema", DocumentSchema, 5000) if (
                    item.schema_id == schema_id and item.status == "active"
                )]
                schema = max(versions, key=lambda item: item.version) if versions else None
        if schema_id and (schema is None or schema.status != "active"):
            raise ValueError("Requested document schema is not active")
        if profile_id:
            if profile_version:
                profile = await self.get_document_profile(profile_id, int(profile_version))
            else:
                versions = [item for item in await self.list("document_profile", DocumentMappingProfile, 5000) if (
                    item.profile_id == profile_id and item.status == "active"
                )]
                profile = max(versions, key=lambda item: item.version) if versions else None
        if profile_id and (profile is None or profile.status != "active"):
            raise ValueError("Requested document mapping profile is not active")
        if profile is not None:
            document_type = document_type or profile.document_type
            if client_id and profile.client_id != client_id:
                raise ValueError("Mapping profile does not belong to the event client")
        if schema is None and document_type:
            matches = [item for item in await self.list("document_schema", DocumentSchema, 5000) if (
                item.document_type == document_type and item.status == "active"
            )]
            if len(matches) > 1:
                raise ValueError("Multiple active schemas match; specify schema_id")
            schema = matches[0] if matches else None
        if profile is None and client_id and document_type:
            matches = [item for item in await self.list("document_profile", DocumentMappingProfile, 5000) if (
                item.client_id == client_id and item.document_type == document_type and item.status == "active"
            )]
            if len(matches) > 1:
                raise ValueError("Multiple active profiles match; specify profile_id")
            profile = matches[0] if matches else None
        if profile is not None and schema is None:
            raise ValueError("An active canonical schema is required with a mapping profile")
        if schema is not None and document_type and schema.document_type != document_type:
            raise ValueError("Canonical schema does not match the event document type")
        if schema is not None and profile is not None and schema.document_type != profile.document_type:
            raise ValueError("Canonical schema and mapping profile document types differ")
        return schema, profile

    async def register_document_review(self, *, trigger, event: BridgeEvent, result, result_path: Path) -> DocumentReview:
        review_id = str(uuid.uuid5(
            uuid.NAMESPACE_URL, f"document-review:{event.event_id}:{result.sha256}",
        ))
        existing = await self.get("document_review", review_id, DocumentReview)
        if existing is not None:
            return existing
        review = DocumentReview(
            review_id=review_id, document_id=result.document_id, event_id=event.event_id,
            route=trigger.result_event_type, source=event.origin,
            source_record_id=event.source_record_id, correlation_id=event.correlation_id,
            client_id=getattr(result, "client_id", ""), document_type=getattr(result, "document_type", ""),
            schema_id=getattr(result, "schema_id", ""), schema_version=getattr(result, "schema_version", 0),
            profile_id=getattr(result, "profile_id", ""), profile_version=getattr(result, "profile_version", 0),
            document_ref=getattr(result, "document_ref", ""), source_format=getattr(result, "source_format", "pdf"),
            sha256=result.sha256, page_count=result.page_count, engines=result.engines,
            fields=result.fields, confidence=result.confidence, source_summary=result.summary,
            result_path=str(result_path), preview_path=getattr(result, "preview_path", ""),
            field_evidence=getattr(result, "field_evidence", {}),
            validation_issues=getattr(result, "validation_issues", []),
            review_fields=getattr(result, "review_fields", []),
            unmapped_labels=getattr(result, "unmapped_labels", []),
            provenance={key: {"engines": result.engines, "confidence": result.confidence} for key in result.fields},
        )
        await self.put("document_review", review_id, review, insert_only=True)
        await self.create_task(
            kind="document", title=f"Validate extracted document {result.document_id}",
            platform=event.origin, event_id=event.event_id, document_id=result.document_id,
            evidence={"review_id": review_id, "confidence": result.confidence},
            created_by="document-worker",
        )
        await self.publish(
            "document.review_required", platform=event.origin,
            reference_id=review_id, detail=result.document_id,
        )
        return review

    async def scan_documents(self) -> list[DocumentReview]:
        stored = await self.list("document_review", DocumentReview, 5000)
        reviews = {item.review_id: item for item in stored}
        identities = {(item.document_id, item.sha256) for item in stored}
        output = Path(self.runtime.config.documents.output_dir).resolve()
        if output.is_dir():
            for path in output.glob("*.json"):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if not data.get("review_required") or (data["document_id"], data["sha256"]) in identities:
                        continue
                    review_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"document-review:{data['document_id']}:{data['sha256']}"))
                    review = DocumentReview(
                        review_id=review_id, document_id=data["document_id"], fields=data.get("fields", {}),
                        confidence=data.get("confidence", 0), source_summary=data.get("summary", ""),
                        result_path=str(path), sha256=data.get("sha256", ""), page_count=data.get("page_count", 0),
                        engines=data.get("engines", []), client_id=data.get("client_id", ""),
                        document_type=data.get("document_type", ""), schema_id=data.get("schema_id", ""),
                        schema_version=data.get("schema_version", 0), profile_id=data.get("profile_id", ""),
                        profile_version=data.get("profile_version", 0), document_ref=data.get("document_ref", ""),
                        source_format=data.get("source_format", "pdf"), preview_path=data.get("preview_path", ""),
                        field_evidence=data.get("field_evidence", {}), validation_issues=data.get("validation_issues", []),
                        review_fields=data.get("review_fields", []), unmapped_labels=data.get("unmapped_labels", []),
                        provenance={key: {"engines": data.get("engines", []), "confidence": data.get("confidence", 0)} for key in data.get("fields", {})},
                    )
                    await self.put("document_review", review_id, review)
                    reviews[review_id] = review
                    identities.add((review.document_id, review.sha256))
                except (ValueError, KeyError, OSError):
                    log.warning("Invalid document review artifact", exc_info=True)
        return sorted(reviews.values(), key=lambda item: item.updated_at, reverse=True)

    async def _review_policy(
        self, review: DocumentReview,
    ) -> tuple[DocumentSchema | None, DocumentMappingProfile | None]:
        schema = await self.get_document_schema(review.schema_id, review.schema_version) if review.schema_id else None
        profile = await self.get_document_profile(review.profile_id, review.profile_version) if review.profile_id else None
        if review.schema_id and schema is None:
            raise ValueError("The exact document schema version is no longer available")
        if review.profile_id and profile is None:
            raise ValueError("The exact document mapping profile version is no longer available")
        return schema, profile

    async def correct_document(
        self, review_id: str, actor: str, fields: dict[str, Any],
        aliases: dict[str, list[str]] | None = None,
    ) -> DocumentReview:
        review = await self.get("document_review", review_id, DocumentReview)
        if review is None or review.status not in {"pending", "corrected"}:
            raise ValueError("Document review is not editable")
        schema, profile = await self._review_policy(review)
        corrections = {**review.corrected_fields, **fields}
        if schema is not None:
            values, issues = validate_canonical_values({**review.fields, **corrections}, schema, profile)
            review.validation_issues = issues
            review.review_fields = sorted({item.field for item in issues if item.field})
            for name in fields:
                review.field_evidence[name] = DocumentFieldValue(
                    value=values.get(name, fields[name]), raw_value=fields[name], confidence=1.0,
                    status="invalid" if any(item.field == name and item.severity == "error" for item in issues) else "corrected",
                    evidence={"method": "human_correction", "actor": actor},
                )
        review.corrected_fields = corrections
        if aliases:
            known = {item.name for item in schema.fields} if schema else set(fields)
            if set(aliases) - known:
                raise ValueError("Alias suggestions reference unknown canonical fields")
            if any(not str(label).strip() or len(str(label)) > 500 for labels in aliases.values() for label in labels):
                raise ValueError("Alias suggestions must contain non-empty labels of at most 500 characters")
            review.alias_suggestions = {
                key: sorted({str(label).strip() for label in labels}) for key, labels in aliases.items() if labels
            }
        review.status = "corrected"
        review.reviewer = actor
        review.updated_at = utc_now().isoformat()
        await self.put("document_review", review_id, review)
        await self.audit("document_corrected", actor, review_id, {
            "fields": sorted(fields), "alias_fields": sorted(aliases or {}),
            "validation_errors": sum(item.severity == "error" for item in review.validation_issues),
        })
        return review

    async def _create_mapping_draft(self, review: DocumentReview, actor: str) -> DocumentMappingProfile | None:
        if not review.alias_suggestions:
            return None
        if not review.client_id or not review.document_type:
            raise ValueError("Alias learning requires client and document type context")
        current = await self.get_document_profile(review.profile_id, review.profile_version) if review.profile_id else None
        profile_id = review.profile_id or str(uuid.uuid5(
            uuid.NAMESPACE_URL, f"document-profile:{review.client_id}:{review.document_type}",
        ))
        existing = await self.list("document_profile", DocumentMappingProfile, 5000)
        version = max((item.version for item in existing if item.profile_id == profile_id), default=0) + 1
        aliases = {key: list(values) for key, values in (current.aliases if current else {}).items()}
        for field, labels in review.alias_suggestions.items():
            aliases[field] = sorted(set(aliases.get(field, [])) | set(labels))
        return await self.save_document_profile(
            actor, profile_id=profile_id, version=version, client_id=review.client_id,
            document_type=review.document_type, aliases=aliases,
            required_fields=current.required_fields if current else [],
            date_formats=current.date_formats if current else [],
            examples=[item.model_dump(mode="json") for item in current.examples] if current else [],
            based_on=self._policy_key(current.profile_id, current.version) if current else "",
        )

    async def approve_document(self, review_id: str, actor: str, publish: bool = True) -> DocumentReview:
        review = await self.get("document_review", review_id, DocumentReview)
        if review is None or review.status not in {"pending", "corrected"}:
            raise ValueError("Document review cannot be approved")
        schema, profile = await self._review_policy(review)
        approved_values = {**review.fields, **review.corrected_fields}
        if schema is not None:
            approved_values, issues = validate_canonical_values(approved_values, schema, profile)
            review.validation_issues = issues
            review.review_fields = sorted({item.field for item in issues if item.field})
            if any(item.severity == "error" for item in issues):
                await self.put("document_review", review_id, review)
                raise ValueError("Document approval is blocked by canonical validation errors")
        draft = await self._create_mapping_draft(review, actor)
        if draft is not None:
            review.mapping_draft_id = self._policy_key(draft.profile_id, draft.version)
        review.status = "approved"
        review.reviewer = actor
        review.resolution = "approved_with_corrections" if review.corrected_fields else "approved_as_extracted"
        review.updated_at = utc_now().isoformat()
        result_event_id = ""
        if publish:
            if not review.source_record_id:
                raise ValueError("Document has no source event context; register it through a document trigger first")
            values = {
                "document_id": review.document_id, "document_ref": review.document_ref,
                "sha256": review.sha256, "page_count": review.page_count, "engines": review.engines,
                "source_format": review.source_format, "client_id": review.client_id,
                "document_type": review.document_type, "schema_id": review.schema_id,
                "schema_version": review.schema_version, "profile_id": review.profile_id,
                "profile_version": review.profile_version, "fields": approved_values,
                "field_evidence": {key: value.model_dump(mode="json") for key, value in review.field_evidence.items()},
                "validation": {"status": "passed", "issues": [item.model_dump(mode="json") for item in review.validation_issues]},
                "human_reviewed": True, "reviewer": actor, "review_id": review.review_id,
            }
            event = BridgeEvent(
                event_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"document-approved:{review_id}")),
                event_type=review.route or "document.analyzed", origin=review.source,
                source_record_id=review.source_record_id, source_version=review.sha256,
                correlation_id=review.correlation_id or str(uuid.uuid4()), payload=values,
            )
            await self.runtime.bus.publish(event)
            result_event_id = event.event_id
        await self.put("document_review", review_id, review)
        if review.event_id:
            await self.update_document_job(
                review.event_id, "completed", review_id=review.review_id,
                result_event_id=result_event_id, result_path=review.result_path, error="",
            )
        await self.audit("document_approved", actor, review_id, {
            "published": publish, "mapping_draft_id": review.mapping_draft_id,
        })
        await self.publish("document.approved", platform=review.source, reference_id=review.document_id)
        return review

    async def reject_document(self, review_id: str, actor: str, resolution: str) -> DocumentReview:
        if not resolution:
            raise ValueError("Document rejection requires a reason")
        review = await self.get("document_review", review_id, DocumentReview)
        if review is None or review.status not in {"pending", "corrected"}:
            raise ValueError("Document review cannot be rejected")
        review.status = "rejected"
        review.reviewer = actor
        review.resolution = resolution[:2000]
        review.updated_at = utc_now().isoformat()
        await self.put("document_review", review_id, review)
        if review.event_id:
            await self.update_document_job(review.event_id, "rejected", review_id=review_id, error=review.resolution)
        await self.audit("document_rejected", actor, review_id, {"resolution": review.resolution})
        await self.publish("document.rejected", platform=review.source, reference_id=review_id)
        return review

    async def document_content(self, review_id: str, preview: bool = False) -> tuple[Path, str, str]:
        review = await self.get("document_review", review_id, DocumentReview)
        if review is None:
            raise ValueError("Unknown document review")
        if preview and review.preview_path:
            root = (Path(self.runtime.config.documents.output_dir).resolve() / "previews").resolve()
            path = Path(review.preview_path).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError("Document preview is unavailable")
            return path, "application/pdf", f"{review.document_id}-preview.pdf"
        try:
            path = self.document_repository.path(review.document_ref)
        except ValueError as exc:
            raise ValueError("Document content is unavailable") from exc
        media_types = {
            "pdf": "application/pdf", "doc": "application/msword",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }
        extension = review.source_format if review.source_format in media_types else "bin"
        return path, media_types.get(review.source_format, "application/octet-stream"), f"{review.document_id}.{extension}"
