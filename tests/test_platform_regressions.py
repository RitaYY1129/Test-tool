from __future__ import annotations

import pytest

from testpilot.engines.scenario import step_failure_message
from testpilot.engines.ui_path import build_ui_path


BASE = "http://127.0.0.1:8777"


def test_ui_path_rejects_unknown_locator_engine_instead_of_treating_it_as_css():
    with pytest.raises(ValueError, match="UI 定位方式"):
        build_ui_path("/login", "点击 button=登录\n校验可见 #welcome", BASE)


def test_ui_path_keeps_css_attribute_selectors_and_supported_locators():
    steps = build_ui_path("/login", '点击 button[type="submit"]\n填写 label=用户名 | tester\n校验可见 testid=welcome', BASE)
    assert steps[1]["locator"] == {"by": "css", "value": 'button[type="submit"]'}
    assert steps[2]["locator"] == {"by": "label", "value": "用户名"}
    assert steps[3]["locator"] == {"by": "testid", "value": "welcome"}


def test_step_failure_messages_are_actionable_without_leaking_exception_details():
    invalid = Exception('Locator.click: Unknown engine "button" while parsing selector')
    assert step_failure_message(invalid, {"kind": "ui", "locator": {"by": "css", "value": "button=登录"}}, False) == "元素定位表达式无效，请检查定位方式与定位值。"
    ambiguous = Exception("Error: strict mode violation: locator('#submit') resolved to 2 elements")
    assert "多个页面元素" in step_failure_message(ambiguous, {"kind": "ui", "locator": {"by": "css", "value": "#submit"}}, False)
    timeout = TimeoutError("Timeout 30000ms exceeded")
    assert "超时" in step_failure_message(timeout, {"kind": "ui", "locator": {"by": "css", "value": "#result"}}, True)
    assert step_failure_message(ValueError("性能基准仅支持 GET 或 HEAD 请求。"), {"kind": "performance"}, False) == "性能基准仅支持 GET 或 HEAD 请求。"
    assert "页面打开失败" in step_failure_message(Exception("net::ERR_NAME_NOT_RESOLVED"), {"kind": "ui"}, False)
    assert "步骤执行失败（RuntimeError）" in step_failure_message(RuntimeError("boom"), {"kind": "ui"}, False)
