from __future__ import annotations

from types import SimpleNamespace

import pytest

from testpilot.ui.theme import normalize_ui_scale, scaled_theme


def test_theme_scaling_bounds_and_invalid_values() -> None:
    assert normalize_ui_scale("0.73") == 0.8
    assert normalize_ui_scale(1.26) == 1.3
    assert normalize_ui_scale(1.8) == 1.4
    assert normalize_ui_scale("nan") == 1.0
    assert normalize_ui_scale(None) == 1.0
    assert "font-size: 13px" in scaled_theme(1.0)
    assert "font-size: 10px" in scaled_theme(0.8)
    assert "border: 1px solid" in scaled_theme(0.8)


def test_desktop_resizes_and_runner_tabs_remain_accessible(tmp_path, monkeypatch) -> None:
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QBoxLayout, QScrollArea
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from testpilot.storage.database import Database
    from testpilot.ui import main_window
    from testpilot.ui.theme import apply_theme

    # WebEngine 的渲染与窗口缩放由独立 Windows 导航测试覆盖。
    monkeypatch.setattr(main_window.MainWindow, "_ensure_ui_automation_workspace", lambda self: None)
    settings = {}
    monkeypatch.setattr(
        main_window,
        "QSettings",
        lambda *_: SimpleNamespace(setValue=lambda key, value: settings.__setitem__(key, value)),
    )
    app = QApplication.instance() or QApplication([])
    apply_theme(app, 1.0)
    window = main_window.MainWindow(Database(tmp_path / "ui.db"))
    try:
        window.show()
        endpoint_scroll = window.findChild(QScrollArea, "EndpointAssetScroll")
        window.pages.setCurrentIndex(9)
        window.runner_tabs.insertTab(1, window._runner_results_tab, "任务与结果")
        for width, height in ((1280, 780), (1024, 640), (900, 600)):
            window.resize(width, height)
            app.processEvents()
            assert (window.width(), window.height()) == (width, height)
            for index in range(window.pages.count()):
                window.pages.setCurrentIndex(index)
                app.processEvents()
                assert (window.width(), window.height()) == (width, height)

            window.pages.setCurrentIndex(9)
            for index in range(window.runner_tabs.count()):
                window.runner_tabs.setCurrentIndex(index)
                app.processEvents()
                assert window.runner_workspace_shell.horizontalScrollBarPolicy().name == "ScrollBarAsNeeded"
                if window.runner_workspace_shell.horizontalScrollBar().maximum():
                    assert window.runner_workspace_shell.horizontalScrollBar().isVisible()

        window.pages.setCurrentIndex(1)
        app.processEvents()
        assert endpoint_scroll.horizontalScrollBar().maximum() > 0
        assert endpoint_scroll.horizontalScrollBar().isVisible()
        window.pages.setCurrentIndex(9)
        assert window.runner_filter_layout.direction() == QBoxLayout.TopToBottom
        assert window.runner_metric_layout.itemAtPosition(1, 0) is not None
        window.change_ui_scale(-0.2)
        assert window.zoom_reset_button.text() == "80%"
        window.change_ui_scale(-0.5)
        assert window.zoom_reset_button.text() == "80%"
        window.change_ui_scale(reset=True)
        assert window.zoom_reset_button.text() == "100%"
        assert settings["ui/scale"] == 1.0

        window.resize(1280, 780)
        app.processEvents()
        assert window.runner_filter_layout.direction() == QBoxLayout.LeftToRight
        assert window.runner_metric_layout.itemAtPosition(0, 3) is not None
        window.change_ui_scale(0.4)
        app.processEvents()
        assert window.zoom_reset_button.text() == "140%"
        window.resize(900, 600)
        app.processEvents()
        assert (window.width(), window.height()) == (900, 600)
        assert window.runner_filter_layout.direction() == QBoxLayout.TopToBottom
        QTest.mouseClick(window.zoom_out_button, Qt.LeftButton)
        assert window.click_feedback_bar.isVisible()
        assert window._click_feedback_timer.isActive()
        assert window.zoom_reset_button.text() == "130%"
        QTest.qWait(1050)
        assert not window.click_feedback_bar.isVisible()
        window.zoom_in_button.setFocus()
        QTest.keyClick(window.zoom_in_button, Qt.Key_Space)
        assert window.click_feedback_bar.isVisible()
        assert window.zoom_reset_button.text() == "140%"
        window._click_feedback_timer.stop()
        window._finish_click_feedback()
        window._set_ai_busy(True)
        assert window.click_feedback_bar.isVisible()
        window._finish_click_feedback()
        assert window.click_feedback_bar.isVisible()
        window._set_ai_busy(False)
        assert not window.click_feedback_bar.isVisible()
        window._external_runner_processes[1] = object()
        window._refresh_activity_indicator()
        assert window.click_feedback_bar.isVisible()
        window._external_runner_processes.pop(1)
        window._refresh_activity_indicator()
        assert not window.click_feedback_bar.isVisible()
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
        apply_theme(app, 1.0)
