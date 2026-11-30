from __future__ import annotations

import json
from threading import Event
from types import SimpleNamespace

import pytest


@pytest.fixture
def window(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from testpilot.storage.database import Database
    from testpilot.ui import main_window
    from testpilot.ui.theme import apply_theme

    # WebEngine 的真实渲染由独立 Windows 导航测试覆盖，按钮单测只验证本地控件。
    monkeypatch.setattr(main_window.MainWindow, "_ensure_ui_automation_workspace", lambda self: None)
    monkeypatch.setattr(
        main_window,
        "QSettings",
        lambda *_: SimpleNamespace(setValue=lambda *_: None),
    )
    monkeypatch.setattr(main_window.QMessageBox, "information", lambda *_: None)
    monkeypatch.setattr(main_window.QMessageBox, "warning", lambda *_: None)
    app = QApplication.instance() or QApplication([])
    apply_theme(app, 1.0)
    db = Database(tmp_path / "button-loading.db")
    db.create_project("加载反馈测试项目")
    instance = main_window.MainWindow(db)
    instance.show()
    instance.pages.setCurrentIndex(2)
    app.processEvents()
    try:
        yield instance
    finally:
        instance.close()
        instance.deleteLater()
        app.processEvents()
        apply_theme(app, 1.0)


def _button(window, text):
    from PySide6.QtWidgets import QPushButton

    return next(
        button for button in window.pages.widget(2).findChildren(QPushButton)
        if button.text() == text
    )


def test_workbench_reuses_project_environment_and_drafts(window, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog
    from testpilot.ui.main_window import WORKBENCH_PAGE

    project_id = window.current_project_id
    assert window._nav_buttons[WORKBENCH_PAGE][0].text().strip() == "工作台"
    QTest.mouseClick(window._nav_buttons[WORKBENCH_PAGE][0], Qt.LeftButton)
    assert not window.workbench_generate_button.isEnabled()
    assert window.workbench_import_button.isEnabled()

    spec = tmp_path / "orders.json"
    spec.write_text(json.dumps({
        "openapi": "3.0.0", "info": {"title": "Orders", "version": "1"},
        "paths": {"/orders": {"get": {"responses": {"200": {"description": "OK"}}}}},
    }), encoding="utf-8")
    monkeypatch.setattr(QInputDialog, "getItem", lambda *_: ("OpenAPI / Swagger 文件", True))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(spec), ""))
    QTest.mouseClick(window.workbench_import_button, Qt.LeftButton)
    assert window.workbench_debug_button.isEnabled()
    QTest.mouseClick(window.workbench_debug_button, Qt.LeftButton)
    assert window.pages.currentIndex() == 1
    assert window.endpoint_table.rowCount() == 1
    QTest.mouseClick(window._nav_buttons[WORKBENCH_PAGE][0], Qt.LeftButton)
    window.db.save_environment(project_id, "开发环境", "https://dev.example.test", {})
    window.db.save_environment(project_id, "测试环境", "https://qa.example.test", {})
    window.db.set_setting(f"environment_authorized:{project_id}:测试环境", "1")
    other_id = window.db.create_project("无环境项目")
    window.refresh_projects()
    window._project_changed()
    selector = window.workbench_environment
    selector.setCurrentIndex(selector.findText("测试环境"))
    selector.activated.emit(selector.currentIndex())
    for combo in (window.env_selector, window.endpoint_debug_environment,
                  window.case_environment_filter, window.case_run_environment_filter):
        assert combo.currentText() == "测试环境"
    assert window.base_url.text() == "https://qa.example.test"
    assert window.environment_confirmed.isChecked()

    def unexpected_network_call(*args, **kwargs):
        pytest.fail("本地基础用例生成不应发出网络请求")

    monkeypatch.setattr("httpx.request", unexpected_network_call)
    monkeypatch.setattr("testpilot.ui.main_window.CodexCliProvider", unexpected_network_call)
    for attempt in range(2):
        assert window.workbench_generate_button.isEnabled()
        QApplication.processEvents()
        if attempt == 0:
            QTest.mouseClick(window.workbench_generate_button, Qt.LeftButton)
        else:
            window.workbench_generate_button.click()
        assert window.pages.currentIndex() == 3
        assert window.case_tabs.tabText(window.case_tabs.currentIndex()) == "用例库"
        assert window.case_drawer.isHidden()
        drafts = window.db.list_test_cases(project_id)
        assert len(drafts) == 1 and drafts[0]["review_status"] == "draft"
        QTest.mouseClick(window._nav_buttons[WORKBENCH_PAGE][0], Qt.LeftButton)
        QApplication.processEvents()

    QTest.mouseClick(window.workbench_run_button, Qt.LeftButton)
    assert window.case_tabs.currentIndex() == 1
    assert window.case_run_environment_filter.currentText() == "测试环境"
    QTest.mouseClick(window._nav_buttons[WORKBENCH_PAGE][0], Qt.LeftButton)
    selector = window.workbench_project
    selector.setCurrentIndex(selector.findData(other_id))
    selector.activated.emit(selector.currentIndex())
    assert window.current_project_id == other_id
    assert not window.environment_confirmed.isChecked()
    assert window.workbench_environment.count() == 1
    assert not window.base_url.text()
    assert "缺少 Base URL" in window.workbench_environment_status.text()
    assert not window.workbench_generate_button.isEnabled()


def test_auto_login_provides_bearer_token_to_regression_without_exposing_it(window, monkeypatch):
    import httpx
    from testpilot.engines.batch_runner import run_cases
    from testpilot.engines.http_engine import execute_request

    project_id = window.current_project_id
    window.db.add_manual_endpoint(project_id, {"method": "POST", "path": "/auth/login"})
    window.base_url.setText("https://qa.example.test")
    calls = []

    def request(method, url, **kwargs):
        calls.append((method, url))
        if url.endswith("/auth/login"):
            assert kwargs["json"] == {"username": "qa", "password": "test-password"}
            return httpx.Response(200, json={"data": {"accessToken": "test-token"}})
        assert kwargs["headers"]["Authorization"] == "Bearer test-token"
        return httpx.Response(200, json={"orders": []})

    monkeypatch.setattr(httpx, "request", request)
    variables = window._prepare_auto_auth({"TEST_USERNAME": "qa", "TEST_PASSWORD": "test-password"})
    results, summary = run_cases([{"name": "查询订单", "request": {"method": "GET", "path": "/orders"}}],
                                 window.base_url.text(), variables=variables)
    assert len(calls) == 2
    assert summary["passed"] == 1
    assert results[0]["request"]["headers"]["Authorization"] == "***"
    login = execute_request("POST", window.base_url.text(), "/auth/login",
                            body={"username": "qa", "password": "test-password"})
    assert login.body["data"]["accessToken"] == "***"
    assert not login.bearer_token


def test_endpoint_trial_previews_runs_and_saves_selected_variants(window, monkeypatch):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPushButton
    from testpilot.ui.endpoint_trials import EndpointTrialDialog

    project_id = window.current_project_id
    endpoint_id = window.db.add_manual_endpoint(project_id, {
        "method": "GET", "path": "/tasks", "parameters": [
            {"name": "limit", "location": "query", "required": True, "example": 7,
             "schema": {"type": "integer", "minimum": 1, "maximum": 10}},
        ],
    })
    window.go_to_page(1)
    window.refresh_endpoints()
    window.endpoint_table.selectRow(0)
    window.base_url.setText("https://example.test")
    window.environment_confirmed.setChecked(True)
    sent = []

    def request(method, base_url, path, headers, body, params, content_type):
        sent.append((method, base_url, path, params))
        return SimpleNamespace(
            status_code=200 if "limit" in params else 422,
            elapsed_ms=1, headers={}, body={"code": 0},
        )

    monkeypatch.setattr("testpilot.engines.batch_runner.execute_request", request)
    errors = []

    def exercise_dialog():
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, EndpointTrialDialog)
            missing_row = next(index for index, case in enumerate(dialog.cases)
                               if "缺失必填字段 limit" in case["name"])
            assert "limit" in dialog.details.toPlainText()
            dialog.table.item(0, 3).setText("$.code")
            dialog.table.item(0, 4).setText("0")
            dialog.table.item(missing_row, 0).setCheckState(Qt.Checked)
            dialog.table.item(missing_row, 2).setText("400")
            dialog.run_button.click()
            for _ in range(100):
                if dialog.worker is None:
                    break
                QTest.qWait(20)
            assert dialog.worker is None
            assert dialog.table.item(0, 6).text() == "通过"
            assert dialog.table.item(missing_row, 6).text() == "失败"
            dialog.table.selectRow(missing_row)
            assert '"actual": 422' in dialog.details.toPlainText()
            dialog.save_button.click()
            assert "已保存 2 条草稿" in dialog.status.text()
        except BaseException as exc:
            errors.append(exc)
        finally:
            dialog.close()

    QTimer.singleShot(0, exercise_dialog)
    trial = next(button for button in window.pages.widget(1).findChildren(QPushButton)
                 if button.text() == "准备数据并试跑")
    trial.click()
    if errors:
        raise errors[0]
    assert len(sent) == 2
    assert str(sent[0][3]["limit"]) == "7"
    assert sent[1][3] == {}
    cases = window.db.list_test_cases(project_id)
    assert len(cases) == 2
    assert all(case["review_status"] == "draft" and case["endpoint_id"] == endpoint_id for case in cases)
    window.go_to_page(4)
    assert window._report_rows[0]["display_status"] == "失败"
    window._select_report_row(0)
    assert "首个失败结果" in window.report_detail.toPlainText()
    assert "422" in window.report_detail.toPlainText()


def _overlay(button):
    from PySide6.QtWidgets import QWidget

    return button.findChild(QWidget, "ButtonLoadingOverlay")


def _assert_small_loading_indicator(button, expected_name, original_text):
    from PySide6.QtWidgets import QLabel

    overlay = _overlay(button)
    assert overlay is not None and overlay.isVisible()
    assert overlay.accessibleName() == expected_name
    assert overlay.width() <= 20 and overlay.height() <= 20
    assert button.rect().contains(overlay.geometry())
    assert button.width() - overlay.x() <= 32
    assert button.text() == original_text
    assert overlay.findChild(QLabel, "ButtonLoadingCaption") is None
    return overlay


def test_save_environment_button_has_local_loading_and_restores(window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    button = _button(window, "保存测试环境")
    window.base_url.setText("https://example.test")
    QTest.mouseClick(button, Qt.LeftButton)
    overlay = _assert_small_loading_indicator(button, "保存中…", "保存测试环境")
    assert window.db.list_environments(window.current_project_id)
    QTest.qWait(1000)
    assert not overlay.isVisible()
    assert button.text() == "保存测试环境"


def test_regular_project_button_also_has_local_loading(window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPushButton

    window.pages.setCurrentIndex(0)
    QApplication.instance().processEvents()
    button = next(
        item for item in window.pages.widget(0).findChildren(QPushButton)
        if item.text() == "全部展开"
    )
    QTest.mouseClick(button, Qt.LeftButton)
    overlay = _assert_small_loading_indicator(button, "处理中…", "全部展开")
    text_right = (button.width() + button.fontMetrics().horizontalAdvance(button.text())) // 2
    assert overlay.x() + 1 >= text_right
    assert button.text() == "全部展开"
    QTest.qWait(1000)
    assert not overlay.isVisible()
    button.setFocus()
    QTest.keyClick(button, Qt.Key_Space)
    _assert_small_loading_indicator(button, "处理中…", "全部展开")


def test_sidebar_navigation_uses_selection_without_loading_overlay(window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QAbstractButton

    for name in ("NavItem", "MenuHeader"):
        button = next(
            item for item in window.findChildren(QAbstractButton)
            if item.objectName() == name and item.isVisible()
        )
        original_text = button.text()
        QTest.mouseClick(button, Qt.LeftButton)
        assert _overlay(button) is None
        assert button.text() == original_text


def test_workbench_history_combines_results_without_mixing_project_selectors(window):
    from PySide6.QtWidgets import QPushButton
    from testpilot.ui.main_window import WORKBENCH_PAGE

    ui_project = window.db.create_project("UI 独立项目", mode="ui_automation")
    runner_id = window.db.save_runner(ui_project, "playwright")
    runner_run = window.db.create_runner_run(ui_project, runner_id, {
        "run_id": "ui_sample", "environment_id": "测试环境", "metadata": {"kind": "ui"},
    })
    window.db.finish_runner_run(runner_run, {
        "status": "failed", "cases": [{"name": "确认告警", "status": "failed", "data_id": "ALARM-01"}],
    })
    project_id = window.current_project_id
    workflow_id = window.db.save_workflow(project_id, "告警流程", {"steps": []})
    workflow_run = window.db.create_workflow_run(project_id, workflow_id)
    window.db.finish_workflow_run(workflow_run, "failed", {})
    window.db.save_workflow_report(workflow_run, "", "", environment="模拟环境")
    api_run = window.db.create_run(project_id, label="接口报告", environment="测试环境")
    window.db.finish_run(api_run, {"passed": 1})
    window.refresh_projects()
    assert window.projects.findText("UI 独立项目") == -1
    assert window.project_table.rowCount() == 1

    window.go_to_page(WORKBENCH_PAGE)
    window.workbench_report_button.click()
    assert window.pages.currentIndex() == 4
    assert window._nav_buttons[WORKBENCH_PAGE][0].isChecked()
    assert window.breadcrumb.text() == "工作台  /  运行记录"
    assert {row["test_type"] for row in window._report_rows} == {"接口测试", "业务流程", "UI 自动化"}
    window.report_environment_filter.setCurrentText("模拟环境")
    window._apply_report_filters()
    assert [row["test_type"] for row in window._report_rows] == ["业务流程"]
    window._reset_report_filters()
    window.report_type_filter.setCurrentText("UI 自动化")
    window._apply_report_filters()
    assert window.report_table.rowCount() == 1
    assert not window.report_detail_card.isVisible()
    assert [window.report_table.horizontalHeaderItem(i).text() for i in range(4)] == [
        "选择", "运行名称", "所属项目", "执行类型",
    ]
    actions = window.report_table.cellWidget(0, 7)
    view = next(button for button in actions.findChildren(QPushButton)
                if button.text() == "查看")
    view.click()
    assert window.report_detail_card.isVisible()
    assert "ALARM-01" in window.report_detail.toPlainText()
    close = window.report_detail_card.findChild(QPushButton, "ReportDetailClose")
    close.click()
    assert not window.report_detail_card.isVisible()
    view.click()
    assert window.report_detail_card.isVisible()


def test_ui_report_navigation_keeps_ui_category(window, monkeypatch):
    requested = []
    monkeypatch.setattr(window, "_ensure_ui_automation_workspace", lambda: None)
    window.ui_automation_workspace = SimpleNamespace(show_view=requested.append)

    window.go_to_page(15)
    assert window.pages.currentIndex() == 10
    assert requested == ["reports"]
    assert "UI 自动化报告" in window.breadcrumb.text()
    assert window._nav_buttons[14][0].isChecked()
    assert not window._nav_buttons[5][0].isChecked()


def test_environment_validation_button_stays_busy_and_rejects_repeated_click(window, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from testpilot.ui import main_window

    entered = Event()
    release = Event()
    calls = []

    def fake_request(*args, **kwargs):
        calls.append((args, kwargs))
        entered.set()
        if not release.wait(5):
            raise TimeoutError("测试请求等待超时")
        return SimpleNamespace(status_code=200, elapsed_ms=1, headers={}, body="")

    monkeypatch.setattr(main_window, "execute_request", fake_request)
    window.base_url.setText("https://example.test")
    button = _button(window, "▶  开始环境校验")
    try:
        QTest.mouseClick(button, Qt.LeftButton)
        for _ in range(40):
            if entered.is_set():
                break
            QTest.qWait(25)
        assert entered.is_set()
        overlay = _assert_small_loading_indicator(button, "校验中…", "▶  开始环境校验")
        QTest.mouseClick(button, Qt.LeftButton)
        assert len(calls) == 1
    finally:
        release.set()
    for _ in range(80):
        QTest.qWait(25)
        if not overlay.isVisible():
            break
    assert not overlay.isVisible()
    assert len(calls) == 1


def test_switched_environment_does_not_show_stale_validation_result(window):
    from datetime import datetime

    previous = getattr(window, "_validation_response_detail", None)
    window._environment_validation_context = (
        window.current_project_id, "https://old.example.test", 0, datetime.now()
    )
    window._environment_validation_worker = object()
    window.base_url.setText("https://new.example.test")
    window._environment_validation_done(
        SimpleNamespace(status_code=200, elapsed_ms=1, headers={}, body="")
    )
    assert getattr(window, "_validation_response_detail", None) == previous
    assert "已忽略" in window.statusBar().currentMessage()
    assert window._environment_validation_worker is None


def test_api_batch_delete_only_removes_checked_project(window, monkeypatch):
    from PySide6.QtCore import Qt

    retained_id = window.current_project_id
    selected_id = window.db.create_project("待删除接口项目")
    ui_id = window.db.create_project("独立 UI 项目", mode="ui_automation")
    window.refresh_projects()
    assert all(window.project_table.item(row, 0).data(Qt.UserRole) != ui_id
               for row in range(window.project_table.rowCount()))
    for row in range(window.project_table.rowCount()):
        item = window.project_table.item(row, 0)
        if item.data(Qt.UserRole) == selected_id:
            item.setCheckState(Qt.Checked)
    monkeypatch.setattr(window, "_confirm_action", lambda *_: True)
    window.delete_checked_projects()
    assert {project["id"] for project in window.db.list_projects()} == {retained_id, ui_id}


def test_report_batch_delete_respects_project_scope(window, monkeypatch):
    from PySide6.QtCore import Qt

    current_id = window.current_project_id
    other_id = window.db.create_project("其他接口项目")
    selected_report = window.db.save_evidence_report(current_id, "接口报告", "", "", {}, route="external_runner")
    other_report = window.db.save_evidence_report(other_id, "接口报告", "", "", {}, route="external_runner")
    window.go_to_page(4)
    window.refresh_reports()
    row = next(index for index, report in enumerate(window._report_rows)
               if report["source_kind"] == "evidence" and report["id"] == selected_report)
    window.report_table.item(row, 0).setCheckState(Qt.Checked)
    monkeypatch.setattr(window, "_confirm_action", lambda *_: True)
    window._delete_checked_reports()
    assert window.db.list_evidence_reports(current_id) == []
    assert [report["id"] for report in window.db.list_evidence_reports(other_id)] == [other_report]


def test_asset_tree_batch_delete_removes_only_checked_assets(window, monkeypatch):
    from PySide6.QtCore import Qt

    project_id = window.current_project_id
    first_id = window.db.add_manual_endpoint(project_id, {"method": "GET", "path": "/first", "module": "检查"})
    second_id = window.db.add_manual_endpoint(project_id, {"method": "GET", "path": "/second", "module": "检查"})
    window.refresh_projects()
    window.refresh_asset_tree()
    root = window.asset_tree.topLevelItem(0)
    source = root.child(0)
    endpoint = source.child(0).child(0)
    assert endpoint.data(0, Qt.UserRole + 1)["id"] == first_id
    endpoint.setCheckState(0, Qt.Checked)
    monkeypatch.setattr(window, "_confirm_action", lambda *_: True)
    window.delete_checked_assets()
    assert [item["id"] for item in window.db.list_endpoints(project_id)] == [second_id]

    source = window.asset_tree.topLevelItem(0).child(0)
    source.setCheckState(0, Qt.Checked)
    window.delete_checked_assets()
    assert window.db.list_endpoints(project_id) == []
    assert window.db.list_sources(project_id) == []


def test_case_batch_delete_only_uses_checkboxes(window, monkeypatch):
    from PySide6.QtCore import Qt

    project_id = window.current_project_id
    ids = window.db.save_test_cases(project_id, [
        {"name": "保留用例", "request": {"method": "GET", "path": "/keep"}},
        {"name": "删除用例", "request": {"method": "GET", "path": "/delete"}},
    ])
    window.refresh_cases()
    row = next(index for index, case in enumerate(window._case_rows) if case["id"] == ids[1])
    window.case_table.item(row, 0).setCheckState(Qt.Checked)
    monkeypatch.setattr(window, "_confirm_action", lambda *_: True)
    window.delete_checked_cases()
    assert [case["id"] for case in window.db.list_test_cases(project_id)] == [ids[0]]


def test_case_library_keeps_row_and_batch_actions_separate(window, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    project_id = window.current_project_id
    checked_id, current_id, other_id = window.db.save_test_cases(project_id, [
        {"name": "勾选的草稿", "request": {"method": "GET", "path": "/checked"}},
        {"name": "高亮的草稿", "request": {"method": "GET", "path": "/current"}},
        {"name": "此前已确认", "request": {"method": "GET", "path": "/confirmed"}, "review_status": "confirmed"},
    ])
    window.go_to_page(3)
    window.refresh_cases()
    table = window.case_table
    table.setCurrentCell(1, 2)
    table.item(0, 0).setCheckState(Qt.Checked)
    confirm = next(button for button in window.findChildren(type(window.case_library_run))
                   if button.text() == "批量确认")
    QTest.mouseClick(confirm, Qt.LeftButton)
    assert {row["id"]: row["review_status"] for row in window.db.list_test_cases(project_id)} == {
        checked_id: "confirmed", current_id: "draft", other_id: "confirmed",
    }

    table.setCurrentCell(1, 2)
    table.item(0, 0).setCheckState(Qt.Checked)
    calls = []
    monkeypatch.setattr(window, "_start_case_run", lambda cases, _: calls.append([case["id"] for case in cases]))
    assert "勾选用例（1）" in window.case_library_run.text()
    QTest.mouseClick(window.case_library_run, Qt.LeftButton)
    assert calls == [[checked_id]]

    monkeypatch.setattr(window, "_confirm_action", lambda *_: True)
    window.delete_case()
    assert [row["id"] for row in window.db.list_test_cases(project_id)] == [checked_id, other_id]
    assert "已确认用例" in window.case_library_run.text()
    QTest.mouseClick(window.case_library_run, Qt.LeftButton)
    assert calls == [[checked_id], [checked_id, other_id]]


def test_case_run_history_finds_case_names_and_handles_legacy_failures(window):
    from PySide6.QtCore import Qt

    db = window.db
    project_id = window.current_project_id
    completed = db.create_run(project_id, label="成功任务")
    db.finish_run(completed, {"total": 1, "passed": 1})
    partial = db.create_run(project_id, label="回归任务")
    db.save_result(partial, None, {"name": "模拟追溯用例", "status": "failed"})
    db.finish_run(partial, {"total": 1, "failed": 1})
    legacy = db.create_run(project_id, label="旧版任务")
    db.finish_run(legacy, {"total": 1, "error": "任务连接错误"}, status="failed")
    stopped = db.create_run(project_id, label="已停止任务")
    db.finish_run(stopped, {"total": 1, "stopped": True, "skipped": 1}, status="failed")

    def visible_runs():
        tree = window.case_run_history
        return {
            group.child(index).data(0, Qt.UserRole)
            for group_number in range(tree.topLevelItemCount())
            for group in [tree.topLevelItem(group_number)]
            for index in range(group.childCount())
        }

    window.refresh_case_runs()
    assert visible_runs() == {completed, partial, legacy, stopped}
    window.case_run_global_search.setText("模拟追溯用例")
    assert visible_runs() == {partial}
    window.case_run_global_search.clear()
    for caption, expected in (("已完成", {completed}), ("失败", {partial, legacy}), ("已停止", {stopped})):
        window.case_run_status_filter.setCurrentText(caption)
        assert visible_runs() == expected


def test_runner_batch_delete_keeps_unchecked_task(window, monkeypatch):
    from PySide6.QtCore import Qt

    project_id = window.current_project_id
    runner_id = window.db.save_runner(project_id, "batch-test-runner")
    first = window.db.create_runner_run(project_id, runner_id, {"run_id": "batch-first"})
    second = window.db.create_runner_run(project_id, runner_id, {"run_id": "batch-second"})
    for run_id in (first, second):
        window.db.finish_runner_run(run_id, {"status": "passed"})
        window.db.save_evidence_report(project_id, "Runner 报告", "", "", {"platform_run_id": run_id})
    window.refresh_external_runner_runs()
    row = next(index for index, run in enumerate(window._runner_run_rows) if run["id"] == first)
    window.runner_run_table.item(row, 0).setCheckState(Qt.Checked)
    monkeypatch.setattr(window, "_confirm_action", lambda *_: True)
    window.delete_checked_runner_tasks()
    assert window.db.get_runner_run(first) is None
    assert window.db.get_runner_run(second) is not None
    assert all(json.loads(report["summary_json"])["platform_run_id"] != first
               for report in window.db.list_evidence_reports(project_id))


def test_endpoint_batch_delete_only_uses_checked_rows(window, monkeypatch):
    from PySide6.QtCore import Qt

    project_id = window.current_project_id
    first = window.db.add_manual_endpoint(project_id, {"method": "GET", "path": "/delete"})
    second = window.db.add_manual_endpoint(project_id, {"method": "GET", "path": "/keep"})
    window.refresh_endpoints()
    row = next(index for index, endpoint in enumerate(window._endpoint_rows) if endpoint["id"] == first)
    window.endpoint_table.item(row, 0).setCheckState(Qt.Checked)
    monkeypatch.setattr(window, "_confirm_action", lambda *_: True)
    window.delete_checked_endpoints()
    assert [endpoint["id"] for endpoint in window.db.list_endpoints(project_id)] == [second]


def test_case_run_batch_delete_keeps_unchecked_history(window, monkeypatch):
    from PySide6.QtCore import Qt

    project_id = window.current_project_id
    first = window.db.create_run(project_id, label="删除任务")
    second = window.db.create_run(project_id, label="保留任务")
    for run_id in (first, second):
        window.db.finish_run(run_id, {"total": 0}, status="completed")
    window.refresh_case_runs()
    tree = window.case_run_history
    selected = next(group.child(index)
                    for group_index in range(tree.topLevelItemCount())
                    for group in [tree.topLevelItem(group_index)]
                    for index in range(group.childCount())
                    if group.child(index).data(0, Qt.UserRole) == first)
    selected.setCheckState(0, Qt.Checked)
    monkeypatch.setattr(window, "_confirm_action", lambda *_: True)
    window.delete_checked_case_runs()
    assert [run["id"] for run in window.db.list_runs(project_id)] == [second]
