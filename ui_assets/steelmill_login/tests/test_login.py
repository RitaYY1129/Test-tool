"""SteelMill 测试环境登录成功的真实浏览器用例。"""

import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect


@pytest.mark.ui
@pytest.mark.parametrize("case_id", ["UI-AUTH-001"], ids=str)
def test_login_success(page: Page, case_id: str) -> None:
    username = os.environ["STEELMILL_UI_USERNAME"]
    password = os.environ["STEELMILL_UI_PASSWORD"]
    base_url = os.environ["TESTPILOT_UI_BASE_URL"]
    page.goto(base_url, wait_until="domcontentloaded")
    expect(page.get_by_role("heading", name="智慧燃烧控制平台")).to_be_visible()
    page.get_by_role("textbox", name="请输入用户名").fill(username)
    page.get_by_role("textbox", name="请输入密码").fill(password)
    with page.expect_response(lambda response: "/api/auth/login" in response.url and response.request.method == "POST") as login_response:
        page.get_by_role("button", name="登录", exact=True).click()
    response = login_response.value
    assert response.status == 200
    result = response.json()
    assert result.get("isSuccess") is True, result.get("message")
    assert result.get("data", {}).get("user", {}).get("username") == username
    expect(page).not_to_have_url(re.compile(r"#/login$"), timeout=10000)
    expect(page.get_by_role("textbox", name="请输入用户名")).not_to_be_visible()
    artifacts = Path(os.environ["TESTPILOT_UI_ARTIFACTS_DIR"])
    page.screenshot(path=str(artifacts / "login-success.png"))
