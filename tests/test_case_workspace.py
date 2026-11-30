from __future__ import annotations

from types import SimpleNamespace

import pytest


def test_case_workspace_uses_saved_cases_and_run_results(tmp_path, monkeypatch) -> None:
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPoint, QRect, Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel, QTabBar, QTableWidget
    from testpilot.storage.database import Database
    from testpilot.ui.main_window import MainWindow
    from testpilot.ui.theme import apply_theme

    db = Database(tmp_path / "case-workspace.db")
    project_id = db.create_project("碳素")
    case_ids = db.save_test_cases(project_id, [
        {
            "name": "正常请求返回模型选项",
            "priority": "P1",
            "review_status": "confirmed",
            "module": "模型",
            "request": {"method": "GET", "path": "/api/v1/model/options"},
            "assertions": [{"type": "status_code", "expected": 200}],
        },
        {
            "name": "无效的模型 ID 处理",
            "priority": "P0",
            "review_status": "confirmed",
            "module": "模型",
            "risk": "high",
            "request": {"method": "GET", "path": "/api/v1/model/detail"},
            "assertions": [{"type": "status_code", "expected": 403}],
        },
        {
            "name": "待审核创建模型",
            "priority": "P2",
            "review_status": "draft",
            "module": "模型",
            "request": {"method": "POST", "path": "/api/v1/model"},
            "assertions": [{"type": "status_code", "expected": 201}],
        },
    ])
    run_id = db.create_run(project_id)
    db.save_result(run_id, case_ids[0], {
        "case_id": case_ids[0], "name": "正常请求返回模型选项", "status": "passed",
        "status_code": 200, "elapsed_ms": 242,
        "request": {"method": "GET", "path": "/api/v1/model/options"},
        "assertions": [{"type": "status_code", "expected": 200, "actual": 200, "passed": True}],
    })
    db.save_result(run_id, case_ids[1], {
        "case_id": case_ids[1], "name": "无效的模型 ID 处理", "status": "failed",
        "status_code": 200, "elapsed_ms": 328,
        "request": {"method": "GET", "path": "/api/v1/model/detail"},
        "assertions": [{"type": "status_code", "expected": 403, "actual": 200, "passed": False}],
    })
    db.finish_run(run_id, {"total": 3, "passed": 1, "failed": 1, "skipped": 0})

    app = QApplication.instance() or QApplication([])
    apply_theme(app, 1.0)
    window = MainWindow(db)
    try:
        window.show()
        window.go_to_page(3)
        app.processEvents()
        window._case_group_clicked(None, 0)
        combo = window.case_module_filter
        combo.blockSignals(True)
        combo.addItems([f"LongInterfaceModule_{index:02d}" for index in range(25)])
        combo.blockSignals(False)
        combo.showPopup()
        app.processEvents()
        popup = combo.view().window()
        bounds = QRect(window.mapToGlobal(QPoint(0, 0)), window.size())
        assert popup.geometry().top() >= bounds.top()
        assert popup.geometry().bottom() <= bounds.bottom()
        assert popup.width() >= combo.view().fontMetrics().horizontalAdvance(
            combo.itemText(combo.count() - 1)
        ) + 20
        combo.hidePopup()
        window.refresh_case_module_filter()
        QTimer.singleShot(0, lambda: QApplication.activeModalWidget().reject())
        assert not window._confirm_action("删除用例", "确认删除这些用例吗？")
        window.refresh_cases()
        tree = window.case_group_tree
        assert tree.columnCount() == 1
        assert window.case_group_search.actions()
        assert not tree.topLevelItem(0).icon(0).isNull()
        assert tree.topLevelItem(0).data(0, Qt.UserRole + 1) == 3
        module_group = tree.topLevelItem(4)
        QTest.mouseClick(tree.viewport(), Qt.LeftButton, pos=tree.visualItemRect(module_group).center())
        assert module_group.isExpanded()
        QTest.mouseClick(tree.viewport(), Qt.LeftButton, pos=tree.visualItemRect(module_group).center())
        assert not module_group.isExpanded()
        window.case_group_search.setText("模型")
        assert tree.topLevelItem(4).isExpanded()
        assert not tree.topLevelItem(4).child(0).isHidden()
        window.case_group_search.clear()
        tree.setCurrentItem(tree.topLevelItem(4).child(0))
        assert tree.topLevelItem(4).isExpanded()
        tree.setCurrentItem(tree.topLevelItem(0))
        assert window.case_generation_count.text() == "最近生成 3 条"
        assert window.case_table.rowCount() == 3
        window.case_review_status.setCurrentText("待审核")
        assert window.case_table.rowCount() == 1
        assert window.case_table.item(0, 2).text().startswith("待审核创建模型")
        window._show_case_generation_history()
        assert window.case_tabs.currentIndex() == 0
        assert window.case_table.rowCount() == 3

        window.case_tabs.setCurrentIndex(1)
        app.processEvents()
        assert window.case_run_status_badge.isVisible()
        window._show_selected_case_run(None, None)
        assert not window.case_run_status_badge.isVisible()
        window.refresh_case_runs()
        assert window.case_run_stats["passed"].text() == "1"
        assert window.case_run_stats["failed"].text() == "1"
        assert window.case_run_stats["pending"].text() == "1"
        assert window.run_progress.value() == 67
        assert window.case_result_table.rowCount() == 3
        assert window.case_failed_table.rowCount() == 2
        assertion_table = window.case_result_table.findChild(QTableWidget, "CaseAssertionTable")
        assert assertion_table.item(0, 1).text() == "403"
        failure_message = window.case_result_table.findChild(QLabel, "CaseFailureMessage")
        assert "预期状态码 403，实际返回 200" in failure_message.text()
        detail_tabs = window.case_result_table.findChild(QTabBar, "CaseFailureTabBar")
        detail_tabs.setCurrentIndex(1)
        assert detail_tabs.currentIndex() == 1

        window.case_result_abnormal.setChecked(True)
        assert window.case_result_table.rowCount() == 2
        window.case_result_search.setText("不存在的接口")
        assert window.case_result_table.rowCount() == 0
        window.case_result_search.clear()
        assert window.case_result_table.rowCount() == 2
        window._validate_case_run = lambda cases, label: ({}, {})
        window._ai_thread_pool = SimpleNamespace(start=lambda worker: None)
        window._pending_case_run_name = "自定义回归"
        window.max_workers.setValue(3)
        window._start_case_run([db.list_test_cases(project_id)[0]], "已确认用例")
        created = db.list_runs(project_id)[0]
        assert created["label"] == "自定义回归"
        assert created["environment"] == "测试环境"
        assert created["workers"] == 3
        assert created["planned_total"] == 1
        assert not window.case_result_abnormal.isChecked()
        assert window._display_case_results[0]["status"] == "running"
        assert window.case_result_table.rowCount() == 1
        window._case_run_worker = None
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
        apply_theme(app, 1.0)