from __future__ import annotations

import json
import os
from pathlib import Path
import re
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page, expect


ASSETS_ROOT = Path(__file__).resolve().parents[1]
DATA = json.loads((ASSETS_ROOT / "data" / "search.json").read_text(encoding="utf-8"))
assert DATA.get("schema_version") == 1
assert isinstance(DATA.get("cases"), list) and DATA["cases"]
assert len({case["data_id"] for case in DATA["cases"]}) == len(DATA["cases"])


@pytest.mark.ui
@pytest.mark.parametrize("row", DATA["cases"], ids=lambda row: row["data_id"])
def test_baidu_search_scroll_and_open_result(page: Page, row: dict) -> None:
    base_url = os.environ.get("TESTPILOT_UI_BASE_URL", "https://www.baidu.com/")
    artifacts = Path(os.environ.get("TESTPILOT_UI_ARTIFACTS_DIR", "."))
    artifacts.mkdir(parents=True, exist_ok=True)
    page.goto(base_url, wait_until="domcontentloaded")

    # 百度当前首页有隐藏的旧版输入框和重复按钮 ID，选择可见控件。
    search = page.locator("textarea#chat-textarea:visible")
    if not search.count():
        search = page.locator("input#kw:visible")
    expect(search).to_be_visible()
    search.fill(row["keyword"])
    submit = page.locator("button#chat-submit-button:visible")
    if not submit.count():
        submit = page.locator("input#su:visible")
    expect(submit.first).to_be_visible()
    submit.first.click()

    expect(page).to_have_url(re.compile(r"/s\?.*wd="))
    heading = page.locator("h3").filter(has_text=row["result_contains"]).first
    try:
        expect(heading).to_be_visible(timeout=15000)
    except AssertionError:
        if "wappass.baidu.com" in page.url or "百度安全验证" in page.content():
            page.screenshot(path=str(artifacts / "captcha.png"))
            pytest.skip("百度安全验证阻断了独立浏览器会话，需要人工在受控环境完成验证")
        raise
    page.mouse.wheel(0, 800)
    page.wait_for_function("window.scrollY > 0")
    page.screenshot(path=str(artifacts / "search-results.png"))

    with page.expect_popup() as opened:
        heading.locator("a").first.click()
    result_page = opened.value
    result_page.wait_for_load_state("domcontentloaded")
    expect(result_page).to_have_url(re.compile(r"^https?://" + re.escape(row["expected_host"]) + r"/"))
    assert urlparse(result_page.url).hostname == row["expected_host"]
    expect(result_page).to_have_title(re.compile("自动化测试"))
    result_page.screenshot(path=str(artifacts / "result-page.png"))
