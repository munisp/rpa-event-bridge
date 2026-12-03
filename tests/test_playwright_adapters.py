from pathlib import Path

from legacy_bridge.adapters.playwright_browser import PlaywrightSourceAdapter, PlaywrightTargetAdapter
from legacy_bridge.config import (
    AuthenticationConfig,
    BrowserConfig,
    BrowserStep,
    OperationConfig,
    PlaywrightSourceConfig,
    PlaywrightTargetConfig,
    PollConfig,
)
from legacy_bridge.models import BridgeEvent

FIXTURES = Path(__file__).parent


async def test_playwright_source_extracts_versioned_observations():
    config = PlaywrightSourceConfig(
        mode="playwright",
        browser=BrowserConfig(headless=True),
        poll=PollConfig(
            url=(FIXTURES / "browser_source.html").as_uri(),
            row_selector="tr.record",
            record_id_attribute="data-id",
            version_attribute="data-version",
            event_type="customer.changed",
            fields={"name": ".name", "status": ".status"},
        ),
    )
    rows = await PlaywrightSourceAdapter(config, "salesforce").fetch()
    assert len(rows) == 2
    assert rows[0].record_id == "0030001"
    assert rows[0].payload == {"name": "Example Ltd", "status": "qualified"}
    assert rows[0].to_event().origin == "salesforce"


async def test_playwright_target_executes_and_verifies_workflow():
    config = PlaywrightTargetConfig(
        mode="playwright",
        browser=BrowserConfig(headless=True),
        operations={"upsert": OperationConfig(
            target_id_selector="#missing-record-id",
            target_id_selector_candidates=["#record-id"],
            target_id_attribute="data-value",
            steps=[
                BrowserStep(action="goto", url=(FIXTURES / "browser_target.html").as_uri()),
                BrowserStep(action="fill", label="Name", value="{{ payload.name }}"),
                BrowserStep(
                    action="fill", selector="#missing-status", selector_candidates=["#status"],
                    value="{{ payload.status }}",
                ),
                BrowserStep(action="click", role="button", name="Save"),
            ],
            verify=[BrowserStep(
                action="assert_text", selector="#result",
                value="Saved {{ event.source_record_id }}:{{ payload.name }}:{{ payload.status }}",
            )],
        )},
    )
    event = BridgeEvent(
        event_type="customer.changed", origin="custom_app", source_record_id="C-1",
        source_version="1", payload={"name": "Example Ltd", "status": "qualified"},
    )
    result = await PlaywrightTargetAdapter(config).apply("upsert", event)
    assert result.target_record_id == "003999"
    assert result.receipt["verified"] is True


async def test_playwright_reauthenticates_only_after_session_probe_fails(tmp_path):
    page_url = (FIXTURES / "browser_auth.html").as_uri()
    config = PlaywrightTargetConfig(
        mode="playwright",
        browser=BrowserConfig(
            headless=True,
            storage_state=str(tmp_path / "session.json"),
            authentication=AuthenticationConfig(
                check_url=page_url,
                authenticated_selector="#authenticated:text-is('Authenticated')",
                check_timeout_ms=1000,
                login_steps=[
                    BrowserStep(action="fill", selector="#username", value="integration"),
                    BrowserStep(action="fill", selector="#password", value="secret"),
                    BrowserStep(action="click", selector="#login"),
                ],
            ),
        ),
        operations={"check": OperationConfig(
            steps=[],
            verify=[BrowserStep(action="assert_text", selector="#authenticated", value="Authenticated")],
        )},
    )
    event = BridgeEvent(
        event_type="customer.changed", origin="custom_app", source_record_id="C-1",
        source_version="1", payload={},
    )
    result = await PlaywrightTargetAdapter(config, "custom_app").apply("check", event)
    assert result.target_record_id == "C-1"
    assert Path(config.browser.storage_state).is_file()
