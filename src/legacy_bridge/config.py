from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .models import SystemName
from .control_models import FieldMapping


class BusConfig(BaseModel):
    mode: Literal["nats", "memory"] = "nats"
    url: str = "nats://127.0.0.1:4222"
    stream: str = "LEGACY_BRIDGE"
    subject_prefix: str = "legacy.bridge"
    replicas: int = Field(default=1, ge=1, le=5)


class StoreConfig(BaseModel):
    mode: Literal["postgres", "memory"] = "postgres"
    dsn: str = "postgresql://bridge:bridge@127.0.0.1:5432/bridge"


class ProcessingConfig(BaseModel):
    max_attempts: int = Field(default=5, ge=1, le=100)
    retry_base_seconds: float = Field(default=1, gt=0)
    retry_max_seconds: float = Field(default=60, gt=0)
    poll_interval_seconds: float = Field(default=10, gt=0)
    claim_lease_seconds: int = Field(default=180, ge=30)
    fetch_timeout_seconds: float = Field(default=2, gt=0)
    echo_suppression_minutes: int = Field(default=15, ge=1, le=1440)


class RouteConfig(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]+$")
    event_type: str
    source: SystemName
    target: SystemName
    operation: str
    fields: list[str] = Field(default_factory=list)
    mappings: list[FieldMapping] = Field(default_factory=list, max_length=500)
    conflict_policy: Literal["source_wins", "target_wins", "manual"] = "source_wins"
    allow_stale: bool = False
    # Where reconciliation reads this route's records in the target app, when that differs from the target's own
    # polled view (e.g. EspoCRM is watched on #Case, but countries_to_crm writes Accounts). Read on demand only.
    reconcile_view: "PollConfig | None" = None

    @model_validator(mode="after")
    def validate_direction(self) -> "RouteConfig":
        if self.source == self.target:
            raise ValueError("Route source and target must differ")
        return self


class BrowserStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "goto",
        "click",
        "fill",
        "press",
        "select_option",
        "wait_for_selector",
        "wait_for_url",
        "wait_for_timeout",
        "assert_text",
        "screenshot",
        # fetch the PDF a link or embedded viewer points to (with the page's sign-in) and hand it to
        # document intelligence; `value` names the intake source (a documents.triggers source)
        "save_document",
    ]
    selector: str | None = None
    selector_candidates: list[str] = Field(default_factory=list, max_length=10)
    role: str | None = None
    label: str | None = None
    text: str | None = None
    test_id: str | None = None
    placeholder: str | None = None
    name: str | None = None
    exact: bool = False
    value: str | None = None
    url: str | None = None
    timeout_ms: int | None = Field(default=None, ge=1, le=300000)
    path: str | None = None

    @model_validator(mode="after")
    def validate_locator(self) -> "BrowserStep":
        primary = [self.selector is not None, self.role is not None, self.label is not None,
                   self.text is not None, self.test_id is not None, self.placeholder is not None]
        if sum(primary) > 1:
            raise ValueError("Use only one primary locator strategy per browser step")
        if self.name is not None and self.role is None:
            raise ValueError("Accessible name requires the role locator strategy")
        return self


class AuthenticationConfig(BaseModel):
    """Reauthenticate only when the authenticated-session probe fails."""

    check_url: str
    authenticated_selector: str
    authenticated_selector_candidates: list[str] = Field(default_factory=list, max_length=10)
    login_steps: list[BrowserStep]
    check_timeout_ms: int = Field(default=8000, ge=1000, le=60000)


class BrowserConfig(BaseModel):
    headless: bool = True
    storage_state: str | None = None
    timeout_ms: int = Field(default=30000, ge=1000, le=300000)
    screenshot_dir: str = "artifacts"
    authentication: AuthenticationConfig | None = None


class PollConfig(BaseModel):
    url: str
    row_selector: str
    record_id_selector: str | None = None
    record_id_attribute: str | None = None
    version_selector: str | None = None
    version_attribute: str | None = None
    fields: dict[str, str]
    event_type: str
    limit: int = Field(default=100, ge=1, le=1000)
    before: list[BrowserStep] = Field(default_factory=list)


class OperationConfig(BaseModel):
    target_record_id: str = "{{ mapped_record_id or event.source_record_id }}"
    target_id_from_url_regex: str | None = None
    target_id_selector: str | None = None
    target_id_selector_candidates: list[str] = Field(default_factory=list, max_length=10)
    target_id_attribute: str | None = None
    workflow_name: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]+$")
    steps: list[BrowserStep] = Field(default_factory=list)
    verify: list[BrowserStep] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_workflow_source(self) -> "OperationConfig":
        if self.workflow_name and self.steps:
            raise ValueError("Use workflow_name or inline steps, not both")
        return self


class SimulatedSourceConfig(BaseModel):
    mode: Literal["simulated"]
    poll_event_type: str = "record.changed"


class PlaywrightSourceConfig(BaseModel):
    mode: Literal["playwright"]
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    poll: PollConfig


class OutboxSourceConfig(BaseModel):
    mode: Literal["outbox"]
    dsn_env: str = "CUSTOM_APP_DATABASE_URL"
    table: str = "integration_outbox"
    limit: int = Field(default=100, ge=1, le=1000)
    system: SystemName = "custom_app"


class DatabasePollSourceConfig(BaseModel):
    """Identifier-whitelisted PostgreSQL polling with a monotonically increasing version."""

    mode: Literal["database"]
    dsn_env: str = "CUSTOM_APP_DATABASE_URL"
    table: str
    record_id_column: str = "id"
    version_column: str = "updated_at"
    fields: dict[str, str] = Field(default_factory=dict)
    event_type: str = "record.changed"
    limit: int = Field(default=100, ge=1, le=1000)
    system: SystemName = "custom_app"


class FileSourceConfig(BaseModel):
    """Atomic JSON/JSONL drop ingestion; files move to processed only after publication."""

    mode: Literal["file"]
    input_dir: str
    processed_dir: str = "artifacts/capture/processed"
    pattern: str = "*.json*"
    event_type: str = "record.changed"
    system: SystemName = "custom_app"
    limit: int = Field(default=100, ge=1, le=1000)


class CDCSourceConfig(BaseModel):
    """Push-only Debezium/CDC endpoint with explicit record identity and delete routing."""

    mode: Literal["cdc"]
    system: SystemName = "custom_app"
    event_type: str = "record.changed"
    delete_event_type: str = ""
    record_id_field: str = "id"


SourceConfig = Annotated[
    SimulatedSourceConfig | PlaywrightSourceConfig | OutboxSourceConfig |
    DatabasePollSourceConfig | FileSourceConfig | CDCSourceConfig,
    Field(discriminator="mode"),
]


class SimulatedTargetConfig(BaseModel):
    mode: Literal["simulated"]


class PlaywrightTargetConfig(BaseModel):
    mode: Literal["playwright"]
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    before: list[BrowserStep] = Field(default_factory=list)
    operations: dict[str, OperationConfig]


class OpenRPATargetConfig(BaseModel):
    """Durable automation jobs claimed and completed by OpenRPA workflows."""

    mode: Literal["openrpa"]
    poll_interval_seconds: float = Field(default=1.0, gt=0)
    job_timeout_seconds: float = Field(default=300, gt=0)
    lease_seconds: int = Field(default=180, ge=30)


class ExternalRobotTargetConfig(BaseModel):
    """Vendor/desktop/mainframe jobs use the same durable claim and verified-completion contract."""

    mode: Literal["uipath", "automation_anywhere", "desktop", "mainframe"]
    poll_interval_seconds: float = Field(default=1.0, gt=0)
    job_timeout_seconds: float = Field(default=300, gt=0)
    lease_seconds: int = Field(default=180, ge=30)
    terminal_type: Literal["none", "tn3270", "tn5250", "sap_gui", "vdi"] = "none"


TargetConfig = Annotated[
    SimulatedTargetConfig | PlaywrightTargetConfig | OpenRPATargetConfig | ExternalRobotTargetConfig,
    Field(discriminator="mode"),
]


class APIConfig(BaseModel):
    enabled: bool = False
    host: str = "0.0.0.0"
    port: int = Field(default=8081, ge=1024, le=65535)
    api_key_env: str = "BRIDGE_API_KEY"
    max_request_bytes: int = Field(default=1048576, ge=1024, le=67108864)
    docs_enabled: bool = True
    allow_workflow_replay: bool = False


class TelemetryConfig(BaseModel):
    enabled: bool = False
    service_name: str = "legacy-event-bridge"
    environment: str = "development"
    otlp_endpoint: str = "http://127.0.0.1:4318"
    sample_ratio: float = Field(default=1.0, ge=0, le=1)
    export_logs: bool = False


class AvailabilityConfig(BaseModel):
    enabled: bool = True
    host: str = "0.0.0.0"
    port: int = Field(default=8080, ge=1024, le=65535)
    heartbeat_interval_seconds: float = Field(default=5, gt=0)
    listener_stale_after_seconds: float = Field(default=45, gt=0)
    synthetic_routes: list[str] = Field(default_factory=list)
    synthetic_interval_seconds: float = Field(default=60, gt=0)
    synthetic_timeout_seconds: float = Field(default=45, gt=0)


DOCUMENT_HINT_KEYS = ("client_id", "document_type", "schema_id", "profile_id")


class DocumentTriggerConfig(BaseModel):
    source: SystemName
    event_type: str = "document.uploaded"
    result_event_type: str = "document.analyzed"
    # what a document saved by a replayed workflow (save_document) is read as, unless the step says otherwise
    defaults: dict[str, str] = Field(default_factory=dict)

    @field_validator("defaults")
    @classmethod
    def known_defaults(cls, value: dict[str, str]) -> dict[str, str]:
        unknown = set(value) - set(DOCUMENT_HINT_KEYS)
        if unknown:
            raise ValueError(f"Unknown document defaults: {', '.join(sorted(unknown))}")
        return value


class DocumentSourceConfig(BaseModel):
    base_url: str | None = None
    allowed_hosts: list[str] = Field(default_factory=list)
    allow_http: bool = False
    browser: BrowserConfig = Field(default_factory=BrowserConfig)


class DoclingConfig(BaseModel):
    enabled: bool = True


class PaddleOCRConfig(BaseModel):
    enabled: bool = True
    language: str = "en"
    device: str = "cpu"


class VLMConfig(BaseModel):
    mode: Literal["disabled", "fallback", "always"] = "fallback"
    base_url: str = "http://127.0.0.1:8000/v1"
    model: str = "vision-language-model"
    api_key_env: str = "VLM_API_KEY"
    timeout_seconds: float = Field(default=120, gt=0)
    max_images: int = Field(default=2, ge=0, le=10)


class DocumentsConfig(BaseModel):
    enabled: bool = False
    triggers: list[DocumentTriggerConfig] = Field(default_factory=list)
    sources: dict[SystemName, DocumentSourceConfig] = Field(default_factory=dict)
    input_dir: str = "artifacts/documents/input"
    output_dir: str = "artifacts/documents/results"
    repository_dir: str = "artifacts/documents/repository"
    # An admin may activate a schema or client profile they created themselves (recorded as self-approved in the
    # audit log). Off by default: everyone else still needs a different approver.
    admin_self_approval: bool = False
    max_file_bytes: int = Field(default=52428800, ge=1024)
    max_pages: int = Field(default=200, ge=1, le=5000)
    min_text_chars: int = Field(default=200, ge=0)
    min_page_text_chars: int = Field(default=20, ge=0)
    low_confidence_threshold: float = Field(default=0.85, ge=0, le=1)
    max_event_text_chars: int = Field(default=12000, ge=100)
    include_text_preview: bool = False
    worker_concurrency: int = Field(default=2, ge=1, le=100)
    native_concurrency: int = Field(default=2, ge=1, le=100)
    ocr_concurrency: int = Field(default=1, ge=1, le=100)
    vlm_concurrency: int = Field(default=1, ge=1, le=100)
    conversion_concurrency: int = Field(default=1, ge=1, le=100)
    per_client_concurrency: int = Field(default=2, ge=1, le=100)
    job_timeout_seconds: float = Field(default=600, gt=0, le=86400)
    word_conversion_timeout_seconds: float = Field(default=120, gt=0, le=3600)
    libreoffice_binary: str = "libreoffice"
    docling: DoclingConfig = Field(default_factory=DoclingConfig)
    paddleocr: PaddleOCRConfig = Field(default_factory=PaddleOCRConfig)
    vlm: VLMConfig = Field(default_factory=VLMConfig)


class CircuitBreakerConfig(BaseModel):
    """Per-platform outage policy shared by all workers through the state store."""

    enabled: bool = True
    failure_threshold: int = Field(default=5, ge=1, le=1000)
    recovery_timeout_seconds: float = Field(default=60, gt=0, le=86400)


class PlatformConfig(BaseModel):
    """Operational metadata and isolation policy for one registered legacy platform."""

    enabled: bool = True
    display_name: str | None = Field(default=None, max_length=200)
    owner: str = Field(default="", max_length=200)
    worker_pool: str = Field(default="default", pattern=r"^[a-zA-Z0-9_-]+$")
    max_concurrency: int = Field(default=5, ge=1, le=1000)
    poll_interval_seconds: float | None = Field(default=None, gt=0, le=86400)
    max_poll_interval_seconds: float = Field(default=300, gt=0, le=86400)
    adaptive_polling: bool = False
    polling_jitter_seconds: float = Field(default=0, ge=0, le=60)
    circuit_breaker: CircuitBreakerConfig = Field(default_factory=CircuitBreakerConfig)
    metadata: dict[str, str] = Field(default_factory=dict)


class TemporalConfig(BaseModel):
    """Optional durable orchestration; never used for the event delivery hot path."""

    enabled: bool = False
    address: str = "127.0.0.1:7233"
    namespace: str = "default"
    task_queue: str = "legacy-bridge-governance"


class OIDCConfig(BaseModel):
    enabled: bool = False
    issuer: str = ""
    client_id: str = ""
    client_secret_env: str = "BRIDGE_OIDC_CLIENT_SECRET"
    audience: str = ""
    jwks_url: str = ""
    authorization_endpoint: str = ""
    token_endpoint: str = ""
    redirect_url: str = ""
    session_secret_env: str = "BRIDGE_OIDC_SESSION_SECRET"
    role_claim: str = "roles"
    scopes: str = "openid profile email"
    session_hours: int = Field(default=8, ge=1, le=24)
    cookie_secure: bool = True


class AccessConfig(BaseModel):
    api_key_role: Literal["viewer", "operator", "developer", "approver", "admin"] = "admin"
    oidc: OIDCConfig = Field(default_factory=OIDCConfig)


class NotificationConfig(BaseModel):
    enabled: bool = False
    dispatch_interval_seconds: float = Field(default=2, gt=0, le=300)
    timeout_seconds: float = Field(default=10, gt=0, le=60)
    max_attempts: int = Field(default=5, ge=1, le=20)
    allowed_webhook_hosts: list[str] = Field(default_factory=list)
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username_env: str = "BRIDGE_SMTP_USERNAME"
    smtp_password_env: str = "BRIDGE_SMTP_PASSWORD"
    from_address: str = "bridge@example.com"


class ActionConfig(BaseModel):
    enabled: bool = False
    dispatch_interval_seconds: float = Field(default=1, gt=0, le=300)
    lease_seconds: float = Field(default=120, gt=0, le=3600)
    dispatch_batch_size: int = Field(default=100, ge=1, le=1000)
    worker_concurrency: int = Field(default=4, ge=1, le=100)
    per_client_concurrency: int = Field(default=2, ge=1, le=100)
    per_destination_concurrency: int = Field(default=2, ge=1, le=100)
    max_step_attempts: int = Field(default=10, ge=1, le=20)
    max_backoff_seconds: float = Field(default=300, gt=0, le=86400)
    max_response_bytes: int = Field(default=262144, ge=1024, le=1048576)
    allowed_hosts: list[str] = Field(default_factory=list)


class PreflightConfig(BaseModel):
    online_timeout_seconds: float = Field(default=5, gt=0, le=30)
    allowed_hosts: list[str] = Field(default_factory=list)


class PromotionConfig(BaseModel):
    enabled: bool = False
    artifact_dir: str = "artifacts/promotions"
    git_repository: str = ""
    git_branch: str = "main"
    allow_production: bool = False


class SessionConfig(BaseModel):
    provider: Literal["environment", "kubernetes", "vault", "openbao"] = "environment"
    state_root: str = "artifacts/browser-sessions"
    vault_address: str = ""
    vault_token_env: str = "BRIDGE_VAULT_TOKEN"
    kubernetes_secret_root: str = "/var/run/secrets/legacy-bridge"


class AppConfig(BaseModel):
    bus: BusConfig = Field(default_factory=BusConfig)
    store: StoreConfig = Field(default_factory=StoreConfig)
    processing: ProcessingConfig = Field(default_factory=ProcessingConfig)
    api: APIConfig = Field(default_factory=APIConfig)
    telemetry: TelemetryConfig = Field(default_factory=TelemetryConfig)
    availability: AvailabilityConfig = Field(default_factory=AvailabilityConfig)
    documents: DocumentsConfig = Field(default_factory=DocumentsConfig)
    temporal: TemporalConfig = Field(default_factory=TemporalConfig)
    access: AccessConfig = Field(default_factory=AccessConfig)
    notifications: NotificationConfig = Field(default_factory=NotificationConfig)
    actions: ActionConfig = Field(default_factory=ActionConfig)
    preflight: PreflightConfig = Field(default_factory=PreflightConfig)
    promotion: PromotionConfig = Field(default_factory=PromotionConfig)
    sessions: SessionConfig = Field(default_factory=SessionConfig)
    platforms: dict[SystemName, PlatformConfig] = Field(default_factory=dict)
    routes: list[RouteConfig]
    sources: dict[SystemName, SourceConfig]
    targets: dict[SystemName, TargetConfig]

    @model_validator(mode="after")
    def validate_routes(self) -> "AppConfig":
        # Infer registry entries for legacy v2.x configurations. Explicit entries can
        # add ownership, isolation, and outage policies without duplicating connectors.
        for system in sorted(set(self.sources) | set(self.targets)):
            self.platforms.setdefault(system, PlatformConfig())
        names = [route.name for route in self.routes]
        if len(names) != len(set(names)):
            raise ValueError("Route names must be unique")
        for route in self.routes:
            if route.source not in self.sources:
                raise ValueError(f"Missing source adapter for {route.source}")
            if route.target not in self.targets:
                raise ValueError(f"Missing target adapter for {route.target}")
            disabled = [
                system for system in (route.source, route.target)
                if not self.platforms[system].enabled
            ]
            if disabled:
                raise ValueError(f"Route {route.name} references disabled platforms: {disabled}")
        unknown_synthetic = set(self.availability.synthetic_routes) - set(names)
        if unknown_synthetic:
            raise ValueError(f"Unknown synthetic routes: {sorted(unknown_synthetic)}")
        robot_modes = {"openrpa", "uipath", "automation_anywhere", "desktop", "mainframe"}
        if any(target.mode in robot_modes for target in self.targets.values()) and not self.api.enabled:
            raise ValueError("OpenRPA targets require api.enabled; all robot targets need the authenticated job API")
        if self.documents.enabled:
            if not self.documents.triggers:
                raise ValueError("Document processing requires at least one trigger")
            for trigger in self.documents.triggers:
                if not any(
                    route.source == trigger.source and route.event_type == trigger.result_event_type
                    for route in self.routes
                ):
                    raise ValueError(
                        f"Missing result route for {trigger.source}.{trigger.result_event_type}"
                    )
        return self


_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _expand_env(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_expand_env(item) for item in value]
    if isinstance(value, str):
        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in os.environ:
                raise ValueError(f"Required environment variable {name} is not set")
            return os.environ[name]
        return _ENV_PATTERN.sub(replace, value)
    return value


def load_config(path: str | Path) -> AppConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return AppConfig.model_validate(_expand_env(raw))


RouteConfig.model_rebuild()
