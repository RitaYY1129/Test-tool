"""React 平台页面操作端到端验证。

通过真实 web.py 服务（静态资源为 client/dist）驱动 Chromium，
覆盖项目管理（含删除二次确认弹窗）、工作台、质量门禁与 CI 集成。
运行前提：client/dist 已构建（npm --prefix client run build）。
"""

import json
import os
import re
import threading
from contextlib import contextmanager
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
_LOCAL_BROWSERS = ROOT / ".playwright-browsers"
if _LOCAL_BROWSERS.is_dir():
    # 本地开发沿用仓库内浏览器；CI 使用 playwright install 的默认缓存。
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_LOCAL_BROWSERS))

from playwright.sync_api import expect, sync_playwright  # noqa: E402

from testpilot.storage.database import Database  # noqa: E402
from testpilot.web import Handler, Workspace  # noqa: E402

MAIN_SECTIONS = [
    "workspace", "settings", "projects", "requirements", "releases", "defects",
    "requests", "cases", "api-reports", "suites", "ui-workbench", "web",
    "scenarios", "compat-matrix", "compat-runs", "visual-baselines", "visual-review",
    "a11y-scans", "a11y-issues", "erp", "data-reconciliation", "industrial",
    "fault-injection", "reliability-runs", "performance", "perf-reports", "data",
    "nodes", "runs", "analytics", "coverage", "ci", "system",
]


@contextmanager
def serving(workspace, assets):
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, workspace=workspace, assets=assets))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        worker.join(5)


@pytest.fixture
def webapp(tmp_path):
    db = Database(tmp_path / "ui.db")
    workspace = Workspace(db)
    project = workspace.create_project({"name": "E2E 项目"})["id"]
    with serving(workspace, ROOT / "client" / "dist") as url:
        yield {"db": db, "workspace": workspace, "project": project, "url": url}


@pytest.fixture
def page(webapp):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        yield page
        browser.close()


def open_section(page, url, project, section):
    page.goto(f"{url}/#{section}?project={project}")
    page.locator(".app-shell").wait_for()
    page.locator(".sidebar-footer", has_text="引擎在线").wait_for()


def test_delete_project_dialog_has_no_input_and_removes_project(webapp, page):
    db, workspace, project, url = webapp["db"], webapp["workspace"], webapp["project"], webapp["url"]
    keep = workspace.create_project({"name": "保留项目"})["id"]
    open_section(page, url, project, "projects")
    page.locator(".project-identity").get_by_role("button", name="删除项目").click()
    modal = page.locator("dialog.platform-modal")
    expect(modal).to_be_visible()
    expect(modal).to_contain_text("删除「E2E 项目」会移除其环境、用例、版本和执行记录。")
    assert modal.locator("input").count() == 0
    modal.get_by_role("button", name="确认删除").click()
    expect(modal).to_be_hidden()
    expect(page.locator(".project-center")).to_contain_text("1 个项目")
    assert [row["id"] for row in db.list_projects()] == [keep]
    options = page.get_by_label("当前项目").locator("option")
    expect(options).to_have_count(1)
    expect(options.first).to_have_text("保留项目")


def test_create_project_with_environment_and_release_via_modal(webapp, page):
    db, url = webapp["db"], webapp["url"]
    page.goto(f"{url}/#workspace")
    page.locator(".app-shell").wait_for()
    page.get_by_role("button", name="新建项目").click()
    modal = page.locator("dialog.platform-modal")
    modal.get_by_label("项目名称").fill("回归项目")
    modal.get_by_label("同时新建运行环境").check()
    modal.get_by_label("环境名称").fill("预发布")
    modal.get_by_label("API 测试地址").fill("http://127.0.0.1:5111")
    modal.get_by_label("同时登记发布版本").check()
    modal.get_by_label("版本号").fill("V1.0")
    modal.get_by_label("版本名称").fill("首次发布")
    modal.get_by_label("负责人").fill("测试组")
    modal.get_by_role("button", name="创建项目").click()
    expect(modal).to_be_hidden()
    row = next(item for item in db.list_projects() if item["name"] == "回归项目")
    environment = db.get_environment(row["id"], "预发布")
    assert environment["base_url"] == "http://127.0.0.1:5111"
    assert "V1.0" in db.list_coverage_releases(row["id"])
    expect(page.get_by_label("当前项目")).to_have_value(str(row["id"]))
    expect(page.locator(".project-overview-context")).to_contain_text("预发布")


def test_edit_project_authorizes_environment(webapp, page):
    db, project, url = webapp["db"], webapp["project"], webapp["url"]
    open_section(page, url, project, "projects")
    page.locator(".project-identity").get_by_role("button", name="编辑项目").click()
    modal = page.locator("dialog.platform-modal")
    modal.get_by_label("API 测试地址").fill("http://127.0.0.1:5110")
    modal.get_by_label("确认填写的地址均为授权测试环境").check()
    modal.get_by_role("button", name="保存项目").click()
    expect(modal).to_be_hidden()
    environment = db.get_environment(project, "测试环境")
    assert environment["base_url"] == "http://127.0.0.1:5110"
    assert db.get_setting(f"environment_authorized:{project}:测试环境") == "1"


def test_workbench_metrics_and_review_table(webapp, page):
    db, project, url = webapp["db"], webapp["project"], webapp["url"]
    run_id = db.create_run(project, label="回归执行", environment="测试环境")
    db.finish_run(run_id, {"total": 1, "passed": 0, "failed": 1}, status="failed")
    db.save_test_cases(project, [{"id": "TC-1", "name": "草稿用例", "review_status": "draft",
                                  "request": {"method": "GET", "path": "/ping"}}])
    open_section(page, url, project, "workspace")
    cards = page.locator(".workbench-card")
    expect(cards.filter(has_text="最近执行")).to_contain_text("1")
    expect(cards.filter(has_text="失败")).to_contain_text("1")
    expect(cards.filter(has_text="待审核")).to_contain_text("1")
    expect(page.locator("#workbench-details")).to_contain_text("回归执行")
    expect(page.locator("#workbench-details")).to_contain_text("失败")
    cards.filter(has_text="待审核").click()
    table = page.get_by_role("table", name="待审核用例")
    expect(table).to_contain_text("E2E 项目")
    expect(table).to_contain_text("1 条")


def test_quality_gate_policy_saved_from_coverage_page(webapp, page):
    db, project, url = webapp["db"], webapp["project"], webapp["url"]
    open_section(page, url, project, "coverage")
    page.goto(f"{url}/#coverage?project={project}&view=gate")
    page.locator(".app-shell").wait_for()
    page.get_by_role("button", name="设置门槛").click()
    modal = page.locator("dialog.platform-modal")
    modal.get_by_label("最低通过率（%）").fill("95")
    modal.get_by_label("接口 P95 上限（ms）").fill("1500")
    modal.get_by_label("基础无障碍问题上限").fill("3")
    modal.get_by_role("button", name="保存门槛").click()
    expect(modal).to_be_hidden()
    assert json.loads(db.get_setting(f"quality_gate:{project}")) == {
        "min_pass_rate": 95, "max_p95_ms": 1500, "max_accessibility_issues": 3,
    }
    expect(page.locator("tbody tr", has_text="用例通过率")).to_contain_text("95")
    expect(page.locator("tbody tr", has_text="基础无障碍问题")).to_contain_text("3")


def test_ci_integration_rotates_token_and_lists_feedback(webapp, page):
    db, workspace, project, url = webapp["db"], webapp["workspace"], webapp["project"], webapp["url"]
    open_section(page, url, project, "ci")
    panel = page.locator("section.panel", has_text="CI 自动回流")
    expect(panel).to_contain_text("未配置令牌")
    panel.get_by_role("button", name="生成回流令牌").click()
    token = page.get_by_label("新令牌（仅本次显示）")
    expect(token).to_have_value(re.compile(r".{20,}"))
    expect(panel).to_contain_text("已配置令牌")
    assert db.get_setting(f"ci_token:{project}")
    payload = {"key": "ci:build-1", "environment": "测试环境", "version": "v1",
               "passed": 3, "failed": 0, "error": 0, "skipped": 1, "gate": "passed"}
    with httpx.Client(trust_env=False) as client:
        response = client.post(f"{url}/api/ci/projects/{project}/feedback", json=payload,
                               headers={"Authorization": "Bearer " + token.input_value()})
        assert response.json() == {"received": True, "new": True}
    panel.get_by_role("button", name="刷新").click()
    expect(panel).to_contain_text("ci:build-1")
    expect(panel).to_contain_text("3 / 0")
    runs = workspace.project_action(project, "ci-feedback", None)["runs"]
    assert runs[0]["key"] == "ci:build-1" and runs[0]["gate"] == "passed"


def test_every_main_section_loads_without_client_errors(webapp, page):
    project, url = webapp["project"], webapp["url"]
    console_errors, page_errors, http_errors = [], [], []
    page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.on("response", lambda response: http_errors.append(f"{response.status} {response.url}")
            if response.status >= 400 else None)
    for section in MAIN_SECTIONS:
        open_section(page, url, project, section)
        page.wait_for_timeout(100)
        expect(page.locator(".workspace-title")).not_to_be_empty()
    assert not console_errors, console_errors
    assert not page_errors, page_errors
    assert not http_errors, http_errors


def test_archive_report_list_is_not_hidden_by_statistics_period(webapp, page):
    db, project, url = webapp["db"], webapp["project"], webapp["url"]
    run_id = db.create_run(project, label="历史回归", environment="测试环境")
    db.finish_run(run_id, {"total": 1, "passed": 1}, status="completed")
    with db.connect() as connection:
        connection.execute(
            "UPDATE test_runs SET started_at=datetime('now','-30 days'), "
            "finished_at=datetime('now','-30 days') WHERE id=?", (run_id,),
        )
    open_section(page, url, project, "runs")
    overview = page.locator(".report-overview")
    expect(overview).to_be_visible()
    expect(overview.locator(".report-totals > div").first).to_contain_text("0")
    expect(page.locator("tbody tr", has_text="历史回归")).to_be_visible()


def test_axe_core_wcag_checks_have_no_violations(webapp, page):
    axe_path = ROOT / "client" / "node_modules" / "axe-core" / "axe.min.js"
    if not axe_path.is_file():
        pytest.skip("缺少 axe-core，请先在 client 目录运行 npm ci。")
    axe = axe_path.read_text(encoding="utf-8")
    project, url = webapp["project"], webapp["url"]
    for section in ("workspace", "cases", "requests", "runs", "ci", "system"):
        open_section(page, url, project, section)
        page.evaluate(axe)
        violations = page.evaluate(
            """async () => {
              const result = await axe.run(document, {
                runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22a','wcag22aa']},
                resultTypes: ['violations'],
              });
              return result.violations.map(item => ({
                id: item.id, impact: item.impact,
                nodes: item.nodes.slice(0, 3).map(node => node.target),
              }));
            }"""
        )
        assert not violations, f"{section}: {violations}"


def test_mobile_navigation_and_wide_tables_remain_usable(webapp, page):
    project, url = webapp["project"], webapp["url"]
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{url}/#workspace?project={project}")
    page.locator(".app-shell").wait_for()
    page.locator(".navigation-toggle").wait_for()
    expect(page.locator(".navigation-toggle")).to_be_visible()
    table = page.locator(".workbench-surface table")
    expect(table).to_be_visible()
    box = table.bounding_box()
    assert box and box["width"] >= 640, box
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
    page.locator(".navigation-toggle").click()
    expect(page.locator(".navigation-groups")).to_be_visible()
    page.get_by_role("button", name="接口测试").click()
    page.get_by_role("link", name="接口管理").click()
    expect(page).to_have_url(re.compile(r"#requests\?project="))
    expect(page.locator(".workspace-title")).to_have_text("接口管理")
    expect(page.locator(".navigation-groups")).to_be_hidden()
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")


def test_data_editor_prompts_before_closing_unsaved_changes(webapp, page):
    project, url = webapp["project"], webapp["url"]
    open_section(page, url, project, "data")
    page.get_by_role("button", name="新增数据").click()
    modal = page.locator("dialog.platform-modal")
    expect(modal).to_be_visible()
    modal.get_by_label("数据集名称").fill("未保存数据")
    messages = []
    page.once("dialog", lambda dialog: (messages.append(dialog.message), dialog.dismiss()))
    modal.get_by_role("button", name="关闭窗口").click()
    expect(modal).to_be_visible()
    assert messages and "尚未保存" in messages[0]
    page.once("dialog", lambda dialog: dialog.accept())
    modal.get_by_role("button", name="关闭窗口").click()
    expect(modal).to_be_hidden()
