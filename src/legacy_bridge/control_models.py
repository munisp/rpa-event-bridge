from __future__ import annotations

import re
from typing import Any, Literal
from pydantic import BaseModel, Field, model_validator

from .models import SystemName, utc_now


Role = Literal["viewer", "operator", "developer", "approver", "admin"]


class FieldMapping(BaseModel):
    source: str = Field(min_length=1, max_length=200)
    target: str = Field(min_length=1, max_length=200)
    transform: Literal[
        "direct", "trim", "lower", "upper", "string", "integer", "number",
        "boolean", "iso_date", "constant", "lookup", "coalesce",
    ] = "direct"
    constant: Any = None
    lookup: dict[str, Any] = Field(default_factory=dict)
    fallback: Any = None
    required: bool = False


class PreflightRequest(BaseModel):
    platforms: list[SystemName] = Field(default_factory=list, max_length=100)
    online: bool = False
    actor: str = Field(default="", max_length=200)


class PreflightCheck(BaseModel):
    component: str
    platform: str = ""
    status: Literal["passed", "warning", "failed"]
    detail: str
    remediation: str = ""
    duration_ms: int = Field(default=0, ge=0)


class PreflightReport(BaseModel):
    report_id: str
    status: Literal["passed", "warning", "failed"]
    checks: list[PreflightCheck]
    actor: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())


class HumanTask(BaseModel):
    task_id: str
    kind: Literal["authentication", "conflict", "selector", "document", "business"]
    title: str = Field(min_length=1, max_length=300)
    platform: SystemName | None = None
    route: str = ""
    event_id: str = ""
    workflow_id: str = ""
    document_id: str = ""
    status: Literal["open", "assigned", "resolved", "cancelled"] = "open"
    assignee: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict)
    resolution: str = ""
    created_by: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())
    updated_at: str = Field(default_factory=lambda: utc_now().isoformat())
    expires_at: str | None = None


class NotificationRule(BaseModel):
    rule_id: str
    name: str = Field(min_length=1, max_length=200)
    enabled: bool = True
    event_patterns: list[str] = Field(default_factory=lambda: ["*.failed", "*.dead_letter"], max_length=30)
    severity: Literal["info", "warning", "critical"] = "warning"
    channel: Literal["webhook", "slack", "teams", "email"] = "webhook"
    destination: str = Field(min_length=1, max_length=1000)
    secret_env: str = ""
    dedup_minutes: int = Field(default=15, ge=1, le=1440)
    created_by: str = ""


class NotificationDelivery(BaseModel):
    delivery_id: str
    rule_id: str
    event_type: str
    dedup_key: str
    status: Literal["pending", "sent", "failed"] = "pending"
    attempts: int = 0
    detail: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())
    delivered_at: str | None = None


class LiveEvent(BaseModel):
    sequence: int = 0
    event_type: str
    platform: str = ""
    route: str = ""
    reference_id: str = ""
    detail: str = ""
    occurred_at: str = Field(default_factory=lambda: utc_now().isoformat())


class ConnectorManifest(BaseModel):
    connector_id: str
    name: str = Field(min_length=1, max_length=200)
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    api_version: Literal["v1"] = "v1"
    kind: Literal["source", "target", "bidirectional"]
    modes: list[str] = Field(min_length=1, max_length=30)
    capabilities: list[str] = Field(default_factory=list, max_length=100)
    config_schema: dict[str, Any] = Field(default_factory=dict)
    secret_references: list[str] = Field(default_factory=list)
    isolation: Literal["process", "container"] = "process"
    entry_point: str = Field(default="", max_length=500)
    enabled: bool = True
    created_by: str = ""


class IntegrationTemplate(BaseModel):
    template_id: str
    name: str
    category: Literal["connector", "workflow", "route"]
    version: str = "1.0.0"
    description: str = ""
    configuration: dict[str, Any] = Field(default_factory=dict)
    approved: bool = False
    created_by: str = ""


class ReconciliationFinding(BaseModel):
    finding_id: str
    run_id: str
    route: str
    source_record_id: str
    target_record_id: str = ""
    kind: Literal["missing_target", "field_mismatch", "missing_source", "duplicate_mapping"]
    status: Literal["open", "queued", "resolved", "ignored"] = "open"
    source: dict[str, Any] = Field(default_factory=dict)
    target: dict[str, Any] = Field(default_factory=dict)
    resolution: str = ""
    actor: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())
    resolved_at: str | None = None


class ReconciliationRun(BaseModel):
    run_id: str
    route: str
    status: Literal["completed", "failed"] = "completed"
    scanned: int = 0
    findings: int = 0
    queued: int = 0
    detail: str = ""
    actor: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())


class BrowserSessionInfo(BaseModel):
    session_id: str
    platform: SystemName
    worker_pool: str
    provider: Literal["environment", "kubernetes", "vault", "openbao"] = "environment"
    credential_reference: str = ""
    storage_reference: str = ""
    state: Literal["warming", "healthy", "expired", "quarantined", "revoked"] = "warming"
    generation: int = 1
    sticky_worker: str = ""
    last_probe_at: str | None = None
    expires_at: str | None = None
    detail: str = ""
    updated_at: str = Field(default_factory=lambda: utc_now().isoformat())


class ChangeRequest(BaseModel):
    change_id: str
    title: str = Field(min_length=1, max_length=300)
    environment: Literal["development", "staging", "production"]
    configuration: dict[str, Any]
    sha256: str
    diff: str = ""
    status: Literal["draft", "validated", "approved", "activated", "rejected"] = "draft"
    created_by: str
    approved_by: str = ""
    artifact_path: str = ""
    git_commit: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())
    updated_at: str = Field(default_factory=lambda: utc_now().isoformat())


class CanonicalFieldDefinition(BaseModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$", max_length=200)
    aliases: list[str] = Field(default_factory=list, max_length=100)
    data_type: Literal["string", "integer", "number", "boolean", "date", "datetime", "email"] = "string"
    required: bool = False
    allowed_values: list[Any] = Field(default_factory=list, max_length=500)
    pattern: str = Field(default="", max_length=1000)
    minimum: float | None = None
    maximum: float | None = None


class DocumentCrossFieldRule(BaseModel):
    kind: Literal["date_order", "sum_equals"]
    fields: list[str] = Field(min_length=2, max_length=20)
    target: str = ""
    tolerance: float = Field(default=0.01, ge=0)


class DocumentSchema(BaseModel):
    schema_id: str
    name: str = Field(min_length=1, max_length=200)
    document_type: str = Field(pattern=r"^[a-z][a-z0-9_-]*$", max_length=100)
    version: int = Field(default=1, ge=1)
    fields: list[CanonicalFieldDefinition] = Field(min_length=1, max_length=500)
    cross_field_rules: list[DocumentCrossFieldRule] = Field(default_factory=list, max_length=100)
    status: Literal["draft", "active", "retired"] = "draft"
    created_by: str = ""
    approved_by: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())

    @model_validator(mode="after")
    def validate_fields(self) -> "DocumentSchema":
        names = [item.name for item in self.fields]
        if len(names) != len(set(names)):
            raise ValueError("Canonical schema field names must be unique")
        known = set(names)
        for rule in self.cross_field_rules:
            references = set(rule.fields) | ({rule.target} if rule.target else set())
            if not references <= known:
                raise ValueError("Cross-field rule references an unknown canonical field")
            if rule.kind == "sum_equals" and not rule.target:
                raise ValueError("sum_equals requires a target field")
        return self


class DocumentExample(BaseModel):
    excerpt: str = Field(min_length=1, max_length=4000)
    fields: dict[str, Any] = Field(default_factory=dict, max_length=100)


class DocumentMappingProfile(BaseModel):
    profile_id: str
    client_id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=100)
    document_type: str = Field(pattern=r"^[a-z][a-z0-9_-]*$", max_length=100)
    version: int = Field(default=1, ge=1)
    aliases: dict[str, list[str]] = Field(default_factory=dict, max_length=500)
    required_fields: list[str] = Field(default_factory=list, max_length=500)
    date_formats: list[str] = Field(default_factory=list, max_length=30)
    examples: list[DocumentExample] = Field(default_factory=list, max_length=20)
    status: Literal["draft", "active", "retired"] = "draft"
    based_on: str = ""
    created_by: str = ""
    approved_by: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())


class DocumentCandidate(BaseModel):
    source_label: str = Field(default="", max_length=500)
    value: Any = None
    canonical_field: str = Field(default="", max_length=200)
    confidence: float = Field(default=0.5, ge=0, le=1)
    page: int = Field(default=0, ge=0)
    bounding_box: list[float] = Field(default_factory=list, max_length=4)
    method: str = Field(default="vlm", max_length=100)
    excerpt: str = Field(default="", max_length=500)


class DocumentFieldValue(BaseModel):
    value: Any = None
    raw_value: Any = None
    confidence: float = Field(default=0, ge=0, le=1)
    status: Literal["valid", "invalid", "unresolved", "corrected"] = "unresolved"
    evidence: dict[str, Any] = Field(default_factory=dict)


class DocumentValidationIssue(BaseModel):
    field: str = ""
    code: str
    message: str = Field(max_length=1000)
    severity: Literal["warning", "error"] = "error"


class DocumentIntelligenceJob(BaseModel):
    job_id: str
    event_id: str
    document_id: str
    document_ref: str = ""
    client_id: str = ""
    document_type: str = ""
    schema_id: str = ""
    profile_id: str = ""
    source: SystemName = "custom_app"
    source_record_id: str = ""
    correlation_id: str = ""
    status: Literal["queued", "processing", "review_required", "completed", "failed", "dead_letter", "rejected"] = "queued"
    attempts: int = 0
    error: str = ""
    result_event_id: str = ""
    review_id: str = ""
    result_path: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())
    updated_at: str = Field(default_factory=lambda: utc_now().isoformat())
    completed_at: str | None = None


class DocumentReview(BaseModel):
    review_id: str
    document_id: str
    event_id: str = ""
    route: str = ""
    source: SystemName = "custom_app"
    source_record_id: str = ""
    correlation_id: str = ""
    client_id: str = ""
    document_type: str = ""
    schema_id: str = ""
    schema_version: int = 0
    profile_id: str = ""
    profile_version: int = 0
    document_ref: str = ""
    source_format: str = "pdf"
    sha256: str = ""
    page_count: int = 0
    engines: list[str] = Field(default_factory=list)
    status: Literal["pending", "corrected", "approved", "rejected"] = "pending"
    fields: dict[str, Any] = Field(default_factory=dict)
    corrected_fields: dict[str, Any] = Field(default_factory=dict)
    provenance: dict[str, dict[str, Any]] = Field(default_factory=dict)
    field_evidence: dict[str, DocumentFieldValue] = Field(default_factory=dict)
    validation_issues: list[DocumentValidationIssue] = Field(default_factory=list)
    review_fields: list[str] = Field(default_factory=list)
    unmapped_labels: list[str] = Field(default_factory=list)
    alias_suggestions: dict[str, list[str]] = Field(default_factory=dict)
    mapping_draft_id: str = ""
    confidence: float = Field(default=0, ge=0, le=1)
    source_summary: str = ""
    result_path: str = ""
    preview_path: str = ""
    reviewer: str = ""
    resolution: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())
    updated_at: str = Field(default_factory=lambda: utc_now().isoformat())


class DocumentTrainingSample(BaseModel):
    sample_id: str
    client_id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=100)
    document_type: str = Field(pattern=r"^[a-z][a-z0-9_-]*$", max_length=100)
    schema_id: str
    schema_version: int = Field(ge=1)
    profile_id: str
    profile_version: int = Field(ge=1)
    document_id: str
    document_ref: str = Field(pattern=r"^[a-f0-9]{64}$")
    filename: str = Field(max_length=500)
    media_type: str = Field(max_length=200)
    split: Literal["training", "evaluation"] = "training"
    status: Literal["queued", "processing", "ready", "failed"] = "queued"
    extracted_fields: dict[str, Any] = Field(default_factory=dict)
    field_evidence: dict[str, DocumentFieldValue] = Field(default_factory=dict)
    alias_suggestions: dict[str, list[str]] = Field(default_factory=dict)
    expected_fields: dict[str, Any] = Field(default_factory=dict)
    accepted_aliases: dict[str, list[str]] = Field(default_factory=dict)
    rejected_aliases: dict[str, list[str]] = Field(default_factory=dict)
    absent_fields: list[str] = Field(default_factory=list)
    excerpts: dict[str, str] = Field(default_factory=dict)
    page_count: int = Field(default=0, ge=0)
    engines: list[str] = Field(default_factory=list)
    error: str = Field(default="", max_length=2000)
    created_by: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())
    updated_at: str = Field(default_factory=lambda: utc_now().isoformat())


class DocumentFieldEvaluation(BaseModel):
    expected: int = Field(default=0, ge=0)
    matched: int = Field(default=0, ge=0)
    missing: int = Field(default=0, ge=0)
    incorrect: int = Field(default=0, ge=0)
    accuracy: float = Field(default=0, ge=0, le=1)


class DocumentEvaluation(BaseModel):
    evaluation_id: str
    name: str = Field(min_length=1, max_length=200)
    schema_id: str
    schema_version: int = Field(ge=1)
    profile_id: str
    profile_version: int = Field(ge=1)
    sample_ids: list[str] = Field(min_length=1, max_length=500)
    baseline_evaluation_id: str = ""
    status: Literal["completed", "failed"] = "completed"
    sample_count: int = Field(default=0, ge=0)
    exact_match_rate: float = Field(default=0, ge=0, le=1)
    field_accuracy: float = Field(default=0, ge=0, le=1)
    required_completion_rate: float = Field(default=0, ge=0, le=1)
    validation_pass_rate: float = Field(default=0, ge=0, le=1)
    human_review_rate: float = Field(default=0, ge=0, le=1)
    fields: dict[str, DocumentFieldEvaluation] = Field(default_factory=dict)
    regressions: list[str] = Field(default_factory=list)
    created_by: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())


class ActionCondition(BaseModel):
    path: str = Field(min_length=1, max_length=300)
    operator: Literal["eq", "ne", "in", "contains", "exists", "gt", "gte", "lt", "lte", "matches"] = "eq"
    value: Any = None


_ACTION_PATH = r"^[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*$"
_ACTION_SECRET_KEYS = {
    "password", "token", "secret", "access_token", "refresh_token",
    "client_secret", "api_key", "apikey", "authorization", "content",
    "content_base64", "document_bytes",
}


class ActionOutputField(BaseModel):
    """An explicit, typed response allowlist entry and durable RPA input mapping."""
    source: str = Field(pattern=_ACTION_PATH, max_length=300)
    target: str = Field(pattern=_ACTION_PATH, max_length=300)
    data_type: Literal["string", "number", "integer", "boolean", "date", "datetime", "object", "array"] = "string"
    required: bool = True
    minimum: float | None = None
    maximum: float | None = None

    @model_validator(mode="after")
    def validate_mapping(self) -> "ActionOutputField":
        parts = self.target.split(".")
        if len(parts) < 2 or parts[0] != "payload":
            raise ValueError("Action output targets must be confined to payload.*")
        if any(part.startswith("_") for part in parts[1:]):
            raise ValueError("Action outputs cannot target operational payload fields")
        if any(part.casefold() in _ACTION_SECRET_KEYS or part.casefold().endswith(("_password", "_secret", "_token")) for part in parts[1:]):
            raise ValueError("Action outputs cannot target secret-like or document-byte fields")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("Action output minimum cannot exceed maximum")
        if self.data_type not in {"number", "integer"} and (self.minimum is not None or self.maximum is not None):
            raise ValueError("Action output bounds apply only to number and integer fields")
        return self


class ActionStep(BaseModel):
    step_id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=100)
    name: str = Field(min_length=1, max_length=200)
    kind: Literal[
        "email", "webhook", "oauth2_api", "slack", "teams", "route", "robot",
        "document_analysis", "decision_service",
    ]
    destination: str = Field(default="", max_length=2000)
    secret_env: str = Field(default="", max_length=200)
    method: Literal["POST", "PUT", "PATCH"] = "POST"
    headers: dict[str, str] = Field(default_factory=dict, max_length=30)
    subject: str = Field(default="", max_length=500)
    body: str = Field(default="", max_length=20000)
    payload: dict[str, Any] = Field(default_factory=dict)
    target: str = Field(default="", max_length=64)
    operation: str = Field(default="update", max_length=200)
    token_url: str = Field(default="", max_length=2000)
    client_id_env: str = Field(default="", max_length=200)
    client_secret_env: str = Field(default="", max_length=200)
    scope: str = Field(default="", max_length=1000)
    outputs: list[ActionOutputField] = Field(default_factory=list, max_length=50)
    decision_path: str = Field(default="decision", pattern=_ACTION_PATH, max_length=300)
    allowed_decisions: list[str] = Field(default_factory=lambda: ["allow"], min_length=1, max_length=20)
    review_decisions: list[str] = Field(default_factory=lambda: ["requires_review"], max_length=20)
    timeout_seconds: float = Field(default=30, gt=0, le=3600)
    max_attempts: int = Field(default=3, ge=1, le=20)
    retry_backoff_seconds: float = Field(default=5, gt=0, le=3600)
    approval_required: bool = False

    @model_validator(mode="after")
    def validate_activity(self) -> "ActionStep":
        targets = [output.target for output in self.outputs]
        if len(targets) != len(set(targets)):
            raise ValueError("Action output targets must be unique within a step")
        if self.outputs and self.kind not in {"document_analysis", "decision_service"}:
            raise ValueError("Typed outputs are supported only by document_analysis and decision_service")
        if self.kind == "document_analysis" and not self.outputs:
            raise ValueError("document_analysis requires at least one typed output mapping")
        if self.kind == "decision_service":
            if not self.destination and not self.secret_env:
                raise ValueError("decision_service requires a destination or secret_env")
            if not self.payload:
                raise ValueError("decision_service requires an explicit payload allowlist")
            if set(self.allowed_decisions) & set(self.review_decisions):
                raise ValueError("Decision outcomes cannot be both allowed and review outcomes")
            if any(not value or len(value) > 100 for value in self.allowed_decisions + self.review_decisions):
                raise ValueError("Decision outcome names must be between 1 and 100 characters")
            oauth_fields = (self.token_url, self.client_id_env, self.client_secret_env)
            if any(oauth_fields) and not all(oauth_fields):
                raise ValueError("Decision-service OAuth2 requires token_url and credential environment references")
        return self


class ActionRule(BaseModel):
    rule_id: str
    name: str = Field(min_length=1, max_length=200)
    version: int = Field(default=1, ge=1)
    event_patterns: list[str] = Field(min_length=1, max_length=30)
    conditions: list[ActionCondition] = Field(default_factory=list, max_length=100)
    payload_allowlist: list[str] = Field(default_factory=list, max_length=200)
    execution_mode: Literal["sequential", "parallel"] = "sequential"
    stop_on_failure: bool = True
    steps: list[ActionStep] = Field(min_length=1, max_length=30)
    status: Literal["draft", "active", "retired"] = "draft"
    created_by: str = ""
    approved_by: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())

    @model_validator(mode="after")
    def validate_steps(self) -> "ActionRule":
        ids = [step.step_id for step in self.steps]
        if len(ids) != len(set(ids)):
            raise ValueError("Action step identifiers must be unique")
        for step in self.steps:
            if step.kind in {"webhook", "oauth2_api", "slack", "teams", "email"} and not step.destination and not step.secret_env:
                raise ValueError(f"{step.kind} action requires a destination or secret_env")
            if step.kind in {"route", "robot"} and not step.target:
                raise ValueError(f"{step.kind} action requires a target")
            if step.kind == "oauth2_api" and not all((step.token_url, step.client_id_env, step.client_secret_env)):
                raise ValueError("OAuth2 API actions require token_url and credential environment references")
            if step.kind in {"document_analysis", "decision_service"} and self.execution_mode != "sequential":
                raise ValueError("State-producing document and decision activities require sequential execution")
        return self


class ActionAttempt(BaseModel):
    attempt: int = Field(ge=1)
    started_at: str
    finished_at: str
    outcome: Literal["succeeded", "retry", "failed"]
    idempotency_key: str
    response_status: int | None = None
    response_excerpt: str = Field(default="", max_length=2000)
    detail: str = Field(default="", max_length=2000)


class ActionStepRun(BaseModel):
    step_id: str
    name: str
    kind: str
    status: Literal["pending", "running", "awaiting_approval", "succeeded", "retry_wait", "failed", "dead_letter", "skipped"] = "pending"
    attempts: int = Field(default=0, ge=0)
    next_attempt_at: str | None = None
    approved_by: str = ""
    detail: str = Field(default="", max_length=2000)
    evidence: list[ActionAttempt] = Field(default_factory=list, max_length=100)


class ActionRun(BaseModel):
    run_id: str
    rule_id: str
    rule_version: int = Field(ge=1)
    event_id: str = Field(max_length=200)
    event_type: str = Field(max_length=200)
    client_id: str = Field(default="", max_length=100)
    idempotency_key: str = Field(max_length=200)
    status: Literal["queued", "running", "awaiting_approval", "retry_wait", "completed", "failed", "dead_letter", "cancelled"] = "queued"
    event_context: dict[str, Any] = Field(default_factory=dict)
    steps: list[ActionStepRun]
    available_at: str = Field(default_factory=lambda: utc_now().isoformat())
    revision: int = Field(default=0, ge=0)
    lease_owner: str = ""
    lease_until: str | None = None
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())
    updated_at: str = Field(default_factory=lambda: utc_now().isoformat())
    completed_at: str | None = None


class SelectorSuggestion(BaseModel):
    suggestion_id: str
    workflow_id: str
    step_index: int = Field(ge=0)
    current: dict[str, Any] = Field(default_factory=dict)
    proposed: dict[str, Any] = Field(default_factory=dict)
    strategy: Literal["semantic", "visual_anchor", "element_fingerprint"]
    confidence: float = Field(ge=0, le=1)
    status: Literal["proposed", "accepted", "rejected"] = "proposed"
    evidence: dict[str, Any] = Field(default_factory=dict)
    actor: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())
