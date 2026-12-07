import pytest

from legacy_bridge.config import BrowserStep
from legacy_bridge.recorder import CapturedStep, add_captured, step_from_capture


def test_click_prefers_role_and_keeps_css_fallbacks():
    step, sensitive, describe = step_from_capture({
        "action": "click", "role": "link", "name": "Emails", "candidates": ['a[href="/emails"]', "nav > a:nth-of-type(1)"],
        "describe": "link Emails",
    })
    assert step.role == "link" and step.name == "Emails"
    assert step.selector_candidates == ['a[href="/emails"]', "nav > a:nth-of-type(1)"]
    assert not sensitive and describe == "link Emails"


def test_password_value_is_never_kept():
    step, sensitive, _ = step_from_capture({"action": "fill", "label": "Password", "value": "hunter2", "sensitive": True})
    assert sensitive and step.value == ""
    step, sensitive, _ = step_from_capture({"action": "fill", "label": "API key", "value": "re_123", "hint": "API key"})
    assert sensitive and step.value == ""


def test_plain_fill_keeps_value_and_label_wins_over_role():
    step, sensitive, _ = step_from_capture({"action": "fill", "label": "Email", "role": "textbox", "value": "a@b.c"})
    assert step.label == "Email" and step.role is None and step.value == "a@b.c" and not sensitive


def test_css_only_element_becomes_selector():
    step, _, _ = step_from_capture({"action": "click", "candidates": ["#save"]})
    assert step.selector == "#save" and not step.selector_candidates


def test_unknown_action_and_no_locator_rejected():
    with pytest.raises(ValueError):
        step_from_capture({"action": "evaluate", "selector": "x"})
    with pytest.raises(ValueError):
        step_from_capture({"action": "click"})


def test_repeated_fill_of_one_field_keeps_last_value():
    steps: list[CapturedStep] = []
    add_captured(steps, CapturedStep(BrowserStep(action="fill", label="Email", value="a"), "x"))
    add_captured(steps, CapturedStep(BrowserStep(action="fill", label="Email", value="ab"), "x"))
    add_captured(steps, CapturedStep(BrowserStep(action="fill", label="Name", value="z"), "y"))
    assert [s.step.value for s in steps] == ["ab", "z"]


class _Cfg:
    def __init__(self, platforms):
        self.platforms = platforms


def test_new_app_is_created_saved_and_reloaded(tmp_path):
    from fastapi import HTTPException
    from legacy_bridge.config import PlatformConfig
    from legacy_bridge.recorder import ensure_platform, load_saved_platforms

    path = tmp_path / "platforms.json"
    cfg = _Cfg({"redmine": PlatformConfig(max_concurrency=1)})
    assert ensure_platform(cfg, "hubspot", path) is True
    assert cfg.platforms["hubspot"].max_concurrency == 1 and cfg.platforms["hubspot"].circuit_breaker.enabled
    assert ensure_platform(cfg, "hubspot", path) is False          # second time: already there
    assert ensure_platform(cfg, "redmine", path) is False          # config-file app untouched
    assert "redmine" not in path.read_text()

    fresh = _Cfg({"hubspot": PlatformConfig()})                    # implicit default from a route is replaced
    assert load_saved_platforms(fresh, path) == ["hubspot"]
    assert fresh.platforms["hubspot"].poll_interval_seconds == 60

    explicit = _Cfg({"hubspot": PlatformConfig(max_concurrency=4)})  # explicit config-file settings win
    assert load_saved_platforms(explicit, path) == []
    assert explicit.platforms["hubspot"].max_concurrency == 4

    for bad in ("HubSpot", "1abc", "a", "has-dash", "x" * 70):
        with pytest.raises(HTTPException):
            ensure_platform(cfg, bad, path)
    cfg.platforms["off"] = PlatformConfig(enabled=False)
    with pytest.raises(HTTPException):
        ensure_platform(cfg, "off", path)


def test_missing_or_broken_saved_file_is_harmless(tmp_path):
    from legacy_bridge.recorder import load_saved_platforms
    cfg = _Cfg({})
    assert load_saved_platforms(cfg, tmp_path / "none.json") == []
    (tmp_path / "bad.json").write_text("{not json")
    assert load_saved_platforms(cfg, tmp_path / "bad.json") == [] and cfg.platforms == {}


def test_videos_listed_in_order_and_pruned(tmp_path):
    import os, time as _t
    from legacy_bridge.recorder import prune_videos, workflow_videos
    wid = "976e8e33-b350-4489-817c-375eb6d0e661"
    for name in (f"{wid}.webm", f"{wid}_tab3.webm", f"{wid}_tab2.webm", f"{wid}_tabx.webm"):
        (tmp_path / name).write_bytes(b"v")
    assert [f.name for f in workflow_videos(wid, tmp_path)] == [f"{wid}.webm", f"{wid}_tab2.webm", f"{wid}_tab3.webm"]
    assert workflow_videos("../etc/passwd", tmp_path) == []
    (tmp_path / f"{wid}_tabx.webm").unlink()
    now = _t.time()
    for n in range(4):   # four more recordings, older than wid's
        f = tmp_path / f"{n:08d}-0000-0000-0000-000000000000.webm"; f.write_bytes(b"v"); os.utime(f, (now - 100 - n, now - 100 - n))
    removed = prune_videos(tmp_path, keep=2)
    names = {f.name for f in tmp_path.glob("*.webm")}
    assert f"{wid}_tab2.webm" in names and "00000000-0000-0000-0000-000000000000.webm" in names
    assert removed == 3 and len([n for n in names if not n.startswith(wid)]) == 1


def test_enter_does_not_record_the_field_twice():
    from legacy_bridge.config import BrowserStep
    steps = []
    fill = lambda v: CapturedStep(BrowserStep(action="fill", label="Search", value=v), "Search")
    add_captured(steps, CapturedStep(BrowserStep(action="goto", url="https://x.test/"), "open"))
    add_captured(steps, fill("Lagos"))
    add_captured(steps, CapturedStep(BrowserStep(action="press", label="Search", value="Enter"), "Search"))
    add_captured(steps, fill("Lagos"))          # the change event after Enter: dropped
    assert [s.step.action for s in steps] == ["goto", "fill", "press"]
    add_captured(steps, fill("Abuja"))          # a real new value is kept
    assert [s.step.value for s in steps][-1] == "Abuja"
