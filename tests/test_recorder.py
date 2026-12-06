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
