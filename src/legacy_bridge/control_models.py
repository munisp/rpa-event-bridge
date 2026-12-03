from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field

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


class DocumentReview(BaseModel):
    review_id: str
    document_id: str
    event_id: str = ""
    route: str = ""
    source: SystemName = "custom_app"
    source_record_id: str = ""
    correlation_id: str = ""
    sha256: str = ""
    page_count: int = 0
    engines: list[str] = Field(default_factory=list)
    status: Literal["pending", "corrected", "approved", "rejected"] = "pending"
    fields: dict[str, Any] = Field(default_factory=dict)
    corrected_fields: dict[str, Any] = Field(default_factory=dict)
    provenance: dict[str, dict[str, Any]] = Field(default_factory=dict)
    confidence: float = Field(default=0, ge=0, le=1)
    source_summary: str = ""
    result_path: str = ""
    reviewer: str = ""
    resolution: str = ""
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())
    updated_at: str = Field(default_factory=lambda: utc_now().isoformat())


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
