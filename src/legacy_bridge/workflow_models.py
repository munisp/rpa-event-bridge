from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from .config import BrowserStep, OperationConfig
from .models import SystemName, utc_now


WorkflowStatus = Literal["draft", "validated", "approved", "canary", "active", "retired"]


class WorkflowDefinition(BaseModel):
    """Immutable, replayable UI workflow with a governed rollout lifecycle."""

    workflow_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    platform: SystemName
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=200)
    version: int = Field(ge=1)
    status: WorkflowStatus = "draft"
    target_record_id: str = "{{ mapped_record_id or event.source_record_id }}"
    target_id_from_url_regex: str | None = None
    target_id_selector: str | None = None
    target_id_selector_candidates: list[str] = Field(default_factory=list, max_length=10)
    target_id_attribute: str | None = None
    steps: list[BrowserStep]
    verify: list[BrowserStep] = Field(default_factory=list)
    required_successful_replays: int = Field(default=2, ge=1, le=100)
    successful_replays: int = 0
    replay_failures: int = 0
    last_replay_error: str = Field(default="", max_length=4000)
    last_replay_at: datetime | None = None
    created_by: str = Field(min_length=1, max_length=200)
    approved_by: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    approved_at: datetime | None = None
    promoted_at: datetime | None = None

    def to_operation_config(self) -> OperationConfig:
        return OperationConfig(
            target_record_id=self.target_record_id,
            target_id_from_url_regex=self.target_id_from_url_regex,
            target_id_selector=self.target_id_selector,
            target_id_selector_candidates=self.target_id_selector_candidates,
            target_id_attribute=self.target_id_attribute,
            steps=self.steps,
            verify=self.verify,
        )


class RecordingSession(BaseModel):
    """A mutable capture buffer; completing it creates an immutable draft version."""

    session_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    platform: SystemName
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=200)
    created_by: str = Field(min_length=1, max_length=200)
    status: Literal["recording", "completed", "discarded"] = "recording"
    steps: list[BrowserStep] = Field(default_factory=list)
    verify: list[BrowserStep] = Field(default_factory=list)
    required_successful_replays: int = Field(default=2, ge=1, le=100)
    target_record_id: str = "{{ mapped_record_id or event.source_record_id }}"
    target_id_from_url_regex: str | None = None
    target_id_selector: str | None = None
    target_id_selector_candidates: list[str] = Field(default_factory=list, max_length=10)
    target_id_attribute: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    workflow_id: str | None = None
