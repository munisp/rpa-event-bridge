from __future__ import annotations

import ast
import re
import textwrap
from typing import Any

from .config import AppConfig, BrowserStep
from .models import BridgeEvent
from .store import StateStore
from .telemetry import trace_attributes, traced_async
from .workflow_models import RecordingSession, WorkflowDefinition, WorkflowStatus

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SENSITIVE = re.compile(r"password|passwd|token|secret|api[_-]?key", re.IGNORECASE)


class WorkflowService:
    """Recording, validation, controlled rollout, and replay for legacy UI workflows."""

    def __init__(self, config: AppConfig, store: StateStore, targets: dict[str, Any] | None = None):
        self.config = config
        self.store = store
        self.targets = targets or {}

    def _platform(self, platform: str) -> None:
        if platform not in self.config.platforms or not self.config.platforms[platform].enabled:
            raise ValueError(f"Unknown or disabled platform: {platform}")

    async def start_recording(
        self, platform: str, name: str, created_by: str, required_successful_replays: int = 2,
        **identifiers: Any,
    ) -> RecordingSession:
        self._platform(platform)
        session = RecordingSession(
            platform=platform, name=name, created_by=created_by,
            required_successful_replays=required_successful_replays, **identifiers,
        )
        return await self.store.create_recording_session(session)

    @staticmethod
    def _protect_value(step: BrowserStep, sensitive_env: str | None) -> BrowserStep:
        locator_text = " ".join(filter(None, [
            step.selector, step.label, step.name, step.text, step.test_id, step.placeholder,
        ]))
        if sensitive_env:
            if not _ENV_NAME.fullmatch(sensitive_env):
                raise ValueError("sensitive_env must be a valid environment variable name")
            step.value = "{{ env." + sensitive_env + " }}"
        elif step.value and _SENSITIVE.search(locator_text) and not step.value.startswith("{{ env."):
            raise ValueError("Sensitive input must use sensitive_env; the captured value was not stored")
        return step

    async def add_step(
        self, session_id: str, step: BrowserStep, *, verification: bool = False,
        sensitive_env: str | None = None,
    ) -> RecordingSession:
        session = await self.store.get_recording_session(session_id)
        if session is None or session.status != "recording":
            raise ValueError("Recording session is not active")
        step = self._protect_value(step.model_copy(deep=True), sensitive_env)
        if verification:
            session.verify.append(step)
        else:
            session.steps.append(step)
        return await self.store.save_recording_session(session)

    async def complete_recording(self, session_id: str) -> WorkflowDefinition:
        return await self.store.complete_recording_session(session_id)

    async def import_playwright(
        self, platform: str, name: str, source: str, created_by: str,
        required_successful_replays: int = 2, sensitive_fields: dict[str, str] | None = None,
    ) -> WorkflowDefinition:
        steps, verify = import_playwright_codegen(source, sensitive_fields or {})
        session = await self.start_recording(
            platform, name, created_by, required_successful_replays,
        )
        session.steps = steps
        session.verify = verify
        await self.store.save_recording_session(session)
        return await self.complete_recording(session.session_id)

    async def get(self, workflow_id: str) -> WorkflowDefinition | None:
        return await self.store.get_workflow(workflow_id)

    async def list(self, platform: str | None = None, name: str | None = None) -> list[WorkflowDefinition]:
        return await self.store.list_workflows(platform, name)

    async def create_revision(
        self, workflow_id: str, actor: str, *, steps: list[BrowserStep],
        verify: list[BrowserStep] | None = None,
    ) -> WorkflowDefinition:
        """Create an immutable draft; never edit an approved or active definition in place."""
        current = await self.get(workflow_id)
        if current is None:
            raise ValueError("Unknown workflow")
        session = await self.start_recording(
            current.platform, current.name, actor, current.required_successful_replays,
            target_record_id=current.target_record_id,
            target_id_from_url_regex=current.target_id_from_url_regex,
            target_id_selector=current.target_id_selector,
            target_id_selector_candidates=current.target_id_selector_candidates,
            target_id_attribute=current.target_id_attribute,
        )
        session.steps = [step.model_copy(deep=True) for step in steps]
        session.verify = [step.model_copy(deep=True) for step in (verify if verify is not None else current.verify)]
        await self.store.save_recording_session(session)
        return await self.complete_recording(session.session_id)

    @staticmethod
    def debug_evidence(workflow: WorkflowDefinition) -> dict[str, Any]:
        """Static step diagnostics; remote replay remains separately gated and isolated."""
        issues = []
        locator_actions = {"click", "fill", "press", "select_option", "assert_text"}
        for index, step in enumerate(workflow.steps):
            has_locator = any(getattr(step, key) is not None for key in (
                "selector", "role", "label", "text", "test_id", "placeholder",
            ))
            if step.action in locator_actions and not has_locator:
                issues.append({"step_index": index, "severity": "error", "detail": "Action has no locator"})
            if step.selector and not step.selector_candidates:
                issues.append({"step_index": index, "severity": "warning", "detail": "No selector fallbacks recorded"})
            if step.action == "fill" and step.value is None:
                issues.append({"step_index": index, "severity": "error", "detail": "Fill action has no value"})
        return {
            "workflow_id": workflow.workflow_id, "status": workflow.status,
            "step_count": len(workflow.steps), "verification_count": len(workflow.verify),
            "successful_replays": workflow.successful_replays,
            "required_successful_replays": workflow.required_successful_replays,
            "replay_failures": workflow.replay_failures,
            "last_replay_error": workflow.last_replay_error,
            "issues": issues,
            "steps": [{"index": index, **step.model_dump(mode="json")} for index, step in enumerate(workflow.steps)],
        }

    async def record_replay(
        self, workflow_id: str, successful: bool, detail: str = ""
    ) -> WorkflowDefinition:
        return await self.store.record_workflow_replay(workflow_id, successful, detail)

    @traced_async("bridge.workflow.replay", "workflow-replay")
    async def replay(
        self, workflow_id: str, event: BridgeEvent, mapped_record_id: str | None = None
    ) -> WorkflowDefinition:
        workflow = await self.store.get_workflow(workflow_id)
        if workflow is None:
            raise ValueError("Unknown workflow")
        trace_attributes(
            bridge_platform=workflow.platform, bridge_workflow=workflow.name,
            bridge_workflow_version=workflow.version,
        )
        adapter = self.targets.get(workflow.platform)
        if adapter is None or not hasattr(adapter, "replay_workflow"):
            raise ValueError(f"Platform {workflow.platform} has no replay-capable Playwright target")
        try:
            await adapter.replay_workflow(workflow, event, mapped_record_id)
        except Exception as exc:
            await self.store.record_workflow_replay(
                workflow_id, False, f"{type(exc).__name__}: {exc}",
            )
            raise
        return await self.store.record_workflow_replay(workflow_id, True, "verified replay")

    async def transition(
        self, workflow_id: str, status: WorkflowStatus, actor: str = ""
    ) -> WorkflowDefinition:
        return await self.store.transition_workflow(workflow_id, status, actor)

    async def rollback(self, platform: str, name: str) -> WorkflowDefinition | None:
        self._platform(platform)
        return await self.store.rollback_workflow(platform, name)


def _constant(node: ast.AST) -> Any:
    return ast.literal_eval(node)


def _locator(node: ast.AST) -> dict[str, Any]:
    # Codegen frequently adds .first or .nth(0); both identify the first matching element.
    if isinstance(node, ast.Attribute) and node.attr == "first":
        return _locator(node.value)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "nth":
        if not node.args or _constant(node.args[0]) != 0:
            raise ValueError("Only .first or .nth(0) locator indexes are supported")
        return _locator(node.func.value)
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        raise ValueError("Expected a Playwright page locator expression")
    method = node.func.attr
    if not isinstance(node.func.value, ast.Name) or node.func.value.id != "page":
        raise ValueError(f"Unsupported locator receiver in {method}")
    strategies = {
        "locator": "selector", "get_by_role": "role", "get_by_label": "label",
        "get_by_text": "text", "get_by_test_id": "test_id",
        "get_by_placeholder": "placeholder",
    }
    if method not in strategies or not node.args:
        raise ValueError(f"Unsupported Playwright locator: {method}")
    result = {strategies[method]: _constant(node.args[0])}
    for keyword in node.keywords:
        if keyword.arg in {"name", "exact"}:
            result[keyword.arg] = _constant(keyword.value)
    return result


def import_playwright_codegen(
    source: str, sensitive_fields: dict[str, str] | None = None
) -> tuple[list[BrowserStep], list[BrowserStep]]:
    """Convert a safe Playwright Codegen subset without executing submitted Python."""

    tree = ast.parse(textwrap.dedent(source))
    steps: list[BrowserStep] = []
    verify: list[BrowserStep] = []
    sensitive_fields = sensitive_fields or {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Expr):
            continue
        expression = node.value
        if isinstance(expression, ast.Await):
            expression = expression.value
        if not isinstance(expression, ast.Call) or not isinstance(expression.func, ast.Attribute):
            continue
        method = expression.func.attr
        receiver = expression.func.value
        if method in {"to_contain_text", "to_be_visible"}:
            if not isinstance(receiver, ast.Call) or not receiver.args:
                raise ValueError(f"Unsupported expectation at line {node.lineno}")
            locator = receiver.args[0]
            fields = _locator(locator)
            if method == "to_contain_text":
                if not expression.args:
                    raise ValueError("to_contain_text requires expected text")
                verify.append(BrowserStep(
                    action="assert_text", value=_constant(expression.args[0]), **fields,
                ))
            else:
                verify.append(BrowserStep(action="wait_for_selector", **fields))
            continue
        if not isinstance(receiver, ast.Name) or receiver.id != "page":
            # Locator actions have a locator expression as their receiver.
            try:
                fields = _locator(receiver)
            except ValueError:
                continue
            if method not in {"click", "fill", "press", "select_option"}:
                raise ValueError(f"Unsupported Playwright action {method} at line {node.lineno}")
            value = _constant(expression.args[0]) if expression.args else None
            step = BrowserStep(action=method, value=value, **fields)
            locator_text = " ".join(str(value) for value in fields.values())
            for hint, env_name in sensitive_fields.items():
                if hint.lower() in locator_text.lower():
                    step = WorkflowService._protect_value(step, env_name)
                    break
            else:
                step = WorkflowService._protect_value(step, None)
            steps.append(step)
            continue
        if method == "goto":
            steps.append(BrowserStep(action="goto", url=_constant(expression.args[0])))
        elif method == "wait_for_url":
            steps.append(BrowserStep(action="wait_for_url", url=_constant(expression.args[0])))
        elif method == "wait_for_timeout":
            steps.append(BrowserStep(
                action="wait_for_timeout", value=str(_constant(expression.args[0])),
            ))
        elif method == "screenshot":
            path = next((kw.value for kw in expression.keywords if kw.arg == "path"), None)
            steps.append(BrowserStep(
                action="screenshot", path=_constant(path) if path is not None else "artifacts/recording.png",
            ))
        elif method in {"close", "bring_to_front"}:
            continue
        else:
            raise ValueError(f"Unsupported Playwright page action {method} at line {node.lineno}")
    if not steps:
        raise ValueError("No supported Playwright workflow actions were found")
    return steps, verify
