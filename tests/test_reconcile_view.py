"""countries_to_crm writes EspoCRM Accounts while EspoCRM is watched on its Cases list: reconciliation must read the
route's reconcile_view, or every account looks missing (found by the 2026-12-07 UI test)."""
import asyncio
from types import SimpleNamespace

from legacy_bridge.adapters.playwright_browser import PlaywrightSourceAdapter
from legacy_bridge.config import PlaywrightSourceConfig, PollConfig, RouteConfig
from legacy_bridge.reconcile import fetch_target_rows

CASES = PollConfig(url="http://crm/#Case", row_selector="tr", record_id_attribute="data-id", fields={"name": "td"}, event_type="record.changed")
ACCOUNTS = PollConfig(url="http://crm/#Account", row_selector="tr", record_id_attribute="data-id", fields={"name": "td"}, event_type="country.changed")


def _runtime(monkeypatch, seen):
    async def fake_fetch(self):
        seen.append(self.config.poll.url); return []
    monkeypatch.setattr(PlaywrightSourceAdapter, "fetch", fake_fetch)
    crm = PlaywrightSourceAdapter(PlaywrightSourceConfig(mode="playwright", poll=CASES), "espocrm")
    return SimpleNamespace(sources={"espocrm": crm})


def test_reconcile_view_is_read_when_configured(monkeypatch):
    seen = []
    route = RouteConfig(name="countries_to_crm", event_type="country.changed", source="public_countries", target="espocrm",
                        operation="upsert_account", reconcile_view=ACCOUNTS)
    asyncio.run(fetch_target_rows(_runtime(monkeypatch, seen), route))
    assert seen == ["http://crm/#Account"]


def test_target_view_is_read_without_reconcile_view(monkeypatch):
    seen = []
    route = RouteConfig(name="redmine_to_crm", event_type="record.changed", source="redmine", target="espocrm", operation="upsert_case")
    asyncio.run(fetch_target_rows(_runtime(monkeypatch, seen), route))
    assert seen == ["http://crm/#Case"]
