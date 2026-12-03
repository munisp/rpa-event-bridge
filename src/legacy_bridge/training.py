from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

from .control_models import (
    DocumentEvaluation, DocumentFieldEvaluation, DocumentExample,
    DocumentMappingProfile, DocumentSchema, DocumentTrainingSample,
)
from .documents.intelligence import normalize_label, validate_canonical_values
from .documents.pipeline import DocumentPipeline, safe_id
from .models import utc_now


def _comparable(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        return " ".join(value.strip().casefold().split())
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, list):
        return [_comparable(item) for item in value]
    if isinstance(value, dict):
        return {key: _comparable(item) for key, item in sorted(value.items())}
    return value


class DocumentTrainingMixin:
    """Governed sample annotation and offline evaluation; never publishes document results."""

    def _training_pipeline(self) -> DocumentPipeline:
        pipeline = getattr(self, "_document_training_pipeline", None)
        if pipeline is None:
            pipeline = DocumentPipeline(self.runtime.config.documents)
            self._document_training_pipeline = pipeline
        return pipeline

    async def list_training_samples(self, limit: int = 500) -> list[DocumentTrainingSample]:
        return await self.list("training_sample", DocumentTrainingSample, limit)

    async def get_training_sample(self, sample_id: str) -> DocumentTrainingSample | None:
        return await self.get("training_sample", sample_id, DocumentTrainingSample)

    async def create_training_sample(
        self, actor: str, *, content: bytes, filename: str, client_id: str,
        document_type: str, schema_id: str, schema_version: int | None,
        profile_id: str, profile_version: int | None, split: str = "training",
    ) -> DocumentTrainingSample:
        if not self.runtime.config.documents.enabled:
            raise ValueError("Document intelligence is disabled")
        if not content:
            raise ValueError("A training document is required")
        if len(content) > self.runtime.config.documents.max_file_bytes:
            raise ValueError("Training document exceeds the configured byte limit")
        schema = await self.get_document_schema(schema_id, schema_version)
        profile = await self.get_document_profile(profile_id, profile_version)
        if schema is None or profile is None:
            raise ValueError("Training schema or mapping profile was not found")
        if schema.document_type != document_type or profile.document_type != document_type:
            raise ValueError("Training document type does not match its schema and profile")
        if profile.client_id != client_id:
            raise ValueError("Training client does not match the mapping profile")
        sample_id = str(uuid.uuid4())
        document_id = safe_id(f"training-{sample_id}")
        # Store first, then let the same production preparer validate the real signature.
        reference, path = self.document_repository.put(content)
        sample = DocumentTrainingSample(
            sample_id=sample_id, client_id=client_id, document_type=document_type,
            schema_id=schema.schema_id, schema_version=schema.version,
            profile_id=profile.profile_id, profile_version=profile.version,
            document_id=document_id, document_ref=reference, filename=Path(filename).name[:500],
            media_type="", split=split, status="processing", created_by=actor,
        )
        await self.put("training_sample", sample_id, sample, insert_only=True)
        try:
            result, _ = await asyncio.wait_for(
                self._training_pipeline().analyze(
                    document_id, path, schema=schema, profile=profile,
                    client_id=client_id, document_type=document_type,
                ),
                timeout=self.runtime.config.documents.job_timeout_seconds,
            )
            sample.status = "ready"
            sample.extracted_fields = dict(result.fields)
            sample.field_evidence = dict(result.field_evidence)
            sample.alias_suggestions = {
                field: list(result.unmapped_labels) for field in result.review_fields if result.unmapped_labels
            }
            sample.page_count = result.page_count
            sample.engines = list(result.engines)
            sample.media_type = result.media_type
        except Exception as exc:
            sample.status = "failed"
            sample.error = str(exc)[:2000]
            sample.updated_at = utc_now().isoformat()
            await self.put("training_sample", sample_id, sample)
            raise ValueError(f"Training sample extraction failed: {sample.error}") from exc
        sample.updated_at = utc_now().isoformat()
        await self.put("training_sample", sample_id, sample)
        await self.audit("training_sample_processed", actor, sample_id, {
            "client_id": client_id, "document_type": document_type, "split": split,
            "schema_version": schema.version, "profile_version": profile.version,
        })
        return sample

    async def annotate_training_sample(
        self, sample_id: str, actor: str, *, expected_fields: dict[str, Any],
        accepted_aliases: dict[str, list[str]] | None = None,
        rejected_aliases: dict[str, list[str]] | None = None,
        absent_fields: list[str] | None = None,
    ) -> DocumentTrainingSample:
        sample = await self.get_training_sample(sample_id)
        if sample is None or sample.status != "ready":
            raise ValueError("A ready training sample is required")
        schema = await self.get_document_schema(sample.schema_id, sample.schema_version)
        if schema is None:
            raise ValueError("Training schema is no longer available")
        known = {field.name for field in schema.fields}
        if not known >= set(expected_fields):
            raise ValueError("Expected values contain an unknown canonical field")
        accepted_aliases = accepted_aliases or {}
        rejected_aliases = rejected_aliases or {}
        if not known >= set(accepted_aliases) | set(rejected_aliases):
            raise ValueError("Alias annotation contains an unknown canonical field")
        absent = sorted(set(absent_fields or []))
        if not known >= set(absent):
            raise ValueError("Absent-field annotation contains an unknown canonical field")
        if set(expected_fields) & set(absent):
            raise ValueError("A canonical field cannot have both an expected value and an absent-field decision")
        for field, aliases in accepted_aliases.items():
            if field in rejected_aliases and set(rejected_aliases[field]) & set(aliases):
                raise ValueError("The same source label cannot be accepted and rejected")
            if any(not normalize_label(alias) for alias in aliases):
                raise ValueError("Source-label aliases cannot be empty")
        sample.expected_fields = dict(expected_fields)
        sample.accepted_aliases = {key: sorted(set(value))[:100] for key, value in accepted_aliases.items()}
        sample.rejected_aliases = {key: sorted(set(value))[:100] for key, value in rejected_aliases.items()}
        sample.absent_fields = absent
        excerpts: dict[str, str] = {}
        for field, expected in expected_fields.items():
            evidence = sample.field_evidence.get(field)
            if evidence is None:
                continue
            label = str(evidence.evidence.get("source_label") or evidence.evidence.get("label") or field)
            excerpt = str(evidence.evidence.get("excerpt") or evidence.evidence.get("text") or "")
            if not excerpt:
                raw = evidence.raw_value if evidence.raw_value is not None else expected
                excerpt = f"{label}: {raw}"
            excerpts[field] = excerpt[:4000]
        sample.excerpts = excerpts
        sample.updated_at = utc_now().isoformat()
        await self.put("training_sample", sample_id, sample)
        await self.audit("training_sample_annotated", actor, sample_id, {
            "expected_fields": sorted(expected_fields), "absent_fields": absent,
            "accepted_alias_fields": sorted(accepted_aliases), "rejected_alias_fields": sorted(rejected_aliases),
        })
        return sample

    async def build_training_revision(self, sample_id: str, actor: str) -> dict[str, Any]:
        sample = await self.get_training_sample(sample_id)
        if sample is None or sample.status != "ready" or not sample.expected_fields:
            raise ValueError("Annotate a ready training sample before creating a revision")
        schema = await self.get_document_schema(sample.schema_id, sample.schema_version)
        profile = await self.get_document_profile(sample.profile_id, sample.profile_version)
        if schema is None or profile is None:
            raise ValueError("Source training policy is unavailable")
        aliases = {key: list(value) for key, value in profile.aliases.items()}
        for field, values in sample.accepted_aliases.items():
            rejected = {normalize_label(item) for item in sample.rejected_aliases.get(field, [])}
            aliases[field] = sorted({*aliases.get(field, []), *(
                value for value in values if normalize_label(value) not in rejected
            )})
        examples = list(profile.examples)
        excerpt = "\n".join(sample.excerpts.get(field, "") for field in sample.expected_fields).strip()
        if not excerpt:
            excerpt = "\n".join(f"{field}: {value}" for field, value in sample.expected_fields.items())
        examples.append(DocumentExample(excerpt=excerpt[:4000], fields=dict(sample.expected_fields)))
        draft = await self.save_document_profile(
            actor, **profile.model_dump(exclude={
                "version", "status", "created_by", "approved_by", "created_at",
                "aliases", "examples", "based_on",
            }), aliases=aliases, examples=examples[-20:], based_on=sample_id,
        )
        await self.audit("training_revision_created", actor, sample_id, {
            "profile_id": draft.profile_id, "profile_version": draft.version,
        })
        return {"sample": sample, "profile": draft, "schema": schema}

    async def evaluate_training_policy(
        self, actor: str, *, name: str, schema_id: str, schema_version: int,
        profile_id: str, profile_version: int, sample_ids: list[str],
        baseline_evaluation_id: str = "",
    ) -> DocumentEvaluation:
        schema = await self.get_document_schema(schema_id, schema_version)
        profile = await self.get_document_profile(profile_id, profile_version)
        if schema is None or profile is None:
            raise ValueError("Evaluation schema or mapping profile was not found")
        if len(set(sample_ids)) != len(sample_ids) or not sample_ids:
            raise ValueError("Evaluation requires a unique, non-empty sample set")
        samples = [await self.get_training_sample(item) for item in sample_ids]
        if any(item is None or item.status != "ready" or (not item.expected_fields and not item.absent_fields) for item in samples):
            raise ValueError("Every evaluation sample must be ready and annotated")
        if any(item.split != "evaluation" for item in samples):
            raise ValueError("Evaluation samples must belong to the held-out evaluation split")
        if schema.document_type != profile.document_type or any(
            item.client_id != profile.client_id or item.document_type != schema.document_type for item in samples
        ):
            raise ValueError("Evaluation policy and samples must share the same client and document type")
        field_results: dict[str, DocumentFieldEvaluation] = {}
        exact = 0
        required_total = required_present = 0
        validation_passed = human_review = 0
        for sample in samples:
            assert sample is not None
            result, _ = await asyncio.wait_for(
                self._training_pipeline().analyze(
                    sample.document_id, self.document_repository.path(sample.document_ref),
                    schema=schema, profile=profile, client_id=sample.client_id,
                    document_type=sample.document_type,
                ),
                timeout=self.runtime.config.documents.job_timeout_seconds,
            )
            validation_passed += int(not result.validation_issues)
            human_review += int(result.review_required)
            sample_exact = True
            annotated_fields = sorted(set(sample.expected_fields) | set(sample.absent_fields))
            for field in annotated_fields:
                actual = result.fields.get(field)
                metrics = field_results.setdefault(field, DocumentFieldEvaluation())
                metrics.expected += 1
                if field in sample.absent_fields:
                    if actual in (None, ""):
                        metrics.matched += 1
                    else:
                        metrics.incorrect += 1
                        sample_exact = False
                    continue
                expected = sample.expected_fields[field]
                if actual is None or actual == "":
                    metrics.missing += 1
                    sample_exact = False
                elif _comparable(actual) == _comparable(expected):
                    metrics.matched += 1
                else:
                    metrics.incorrect += 1
                    sample_exact = False
            for field in schema.fields:
                if field.required:
                    required_total += 1
                    if result.fields.get(field.name) not in (None, ""):
                        required_present += 1
            exact += int(sample_exact)
        for metrics in field_results.values():
            metrics.accuracy = metrics.matched / metrics.expected if metrics.expected else 0
        denominator = sum(item.expected for item in field_results.values())
        matched = sum(item.matched for item in field_results.values())
        evaluation = DocumentEvaluation(
            evaluation_id=str(uuid.uuid4()), name=name, schema_id=schema_id,
            schema_version=schema_version, profile_id=profile_id,
            profile_version=profile_version, sample_ids=sample_ids,
            baseline_evaluation_id=baseline_evaluation_id, sample_count=len(samples),
            exact_match_rate=exact / len(samples), field_accuracy=matched / denominator if denominator else 0,
            required_completion_rate=required_present / required_total if required_total else 1,
            validation_pass_rate=validation_passed / len(samples),
            human_review_rate=human_review / len(samples),
            fields=field_results, created_by=actor,
        )
        if baseline_evaluation_id:
            baseline = await self.get("document_evaluation", baseline_evaluation_id, DocumentEvaluation)
            if baseline is None:
                raise ValueError("Baseline evaluation was not found")
            if baseline.schema_id != schema_id or set(baseline.sample_ids) != set(sample_ids):
                raise ValueError("Regression baseline must use the same schema and held-out sample set")
            for field, metrics in field_results.items():
                previous = baseline.fields.get(field)
                if previous and metrics.accuracy + 1e-9 < previous.accuracy:
                    evaluation.regressions.append(
                        f"{field}: {previous.accuracy:.1%} → {metrics.accuracy:.1%}"
                    )
        await self.put("document_evaluation", evaluation.evaluation_id, evaluation, insert_only=True)
        await self.audit("training_policy_evaluated", actor, evaluation.evaluation_id, {
            "sample_count": len(samples), "field_accuracy": evaluation.field_accuracy,
            "regressions": len(evaluation.regressions),
        })
        return evaluation

    async def list_document_evaluations(self, limit: int = 200) -> list[DocumentEvaluation]:
        return await self.list("document_evaluation", DocumentEvaluation, limit)
