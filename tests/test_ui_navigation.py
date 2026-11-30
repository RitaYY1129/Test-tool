from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_first_ui_navigation_preserves_native_window_and_api_project(tmp_path):
    pytest.importorskip("PySide6")
    if sys.platform != "win32":
        pytest.skip("需要 Windows 原生窗口验证首次嵌入 WebEngine 的窗口生命周期")
    env = {**os.environ, "QT_QPA_PLATFORM": "windows", "PYTHONIOENCODING": "utf-8"}
    root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = str(root / "src")
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), str(tmp_path)],
        cwd=root, env=env, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _check_navigation(root):
    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtGui import QPlatformSurfaceEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from testpilot import main
    from testpilot.app import bootstrap
    from testpilot.storage.database import Database
    from testpilot.storage.ui_automation import EMPTY_WORKSPACE, UIAutomationStore
    from testpilot.ui.main_window import MainWindow

    database = Database(root / "navigation.db")
    api_id = database.create_project("接口项目")
    database.create_project("UI 平台项目", mode="ui_automation")
    UIAutomationStore(database).save({
        **EMPTY_WORKSPACE, "projects": [{"id": "ui_sample", "name": "UI 示例项目"}],
    })
    holder = []
    errors = []

    class SurfaceObserver(QObject):
        def __init__(self):
            super().__init__()
            self.destroyed_surfaces = 0

        def eventFilter(self, watched, event):
            if (event.type() == QEvent.PlatformSurface
                    and event.surfaceEventType() == QPlatformSurfaceEvent.SurfaceAboutToBeDestroyed):
                self.destroyed_surfaces += 1
            return False

    def build_window():
        window = MainWindow(database)
        holder.append(window)
        return window

    def verify(app):
        window = holder[0]
        observer = SurfaceObserver()
        window.windowHandle().installEventFilter(observer)
        QTest.qWait(200)
        native_id = int(window.winId())
        geometry = window.geometry()
        workspace = None
        try:
            window.menu_scroll.ensureWidgetVisible(window._nav_buttons[10][0])
            QTest.mouseClick(window._nav_buttons[10][0], Qt.LeftButton)
            workspace = window.ui_automation_workspace
            deadline = 0
            while not workspace._loaded and deadline < 10000:
                QTest.qWait(50)
                deadline += 50
            assert workspace._loaded, "UI 自动化页面未实际加载"
            assert observer.destroyed_surfaces == 0, "首次进入 UI 自动化重建了主窗口"
            assert int(window.winId()) == native_id, "主窗口原生句柄发生变化"
            assert window.geometry() == geometry
            assert window.isVisible()
            assert window.pages.currentWidget() is window.ui_automation_page
            assert window._nav_buttons[10][0].isChecked()
            assert not any(button.isChecked() for button in window._nav_buttons[0])
            assert "UI 自动化" in window.breadcrumb.text()
            assert window.current_project_id == api_id
            assert window.project_table.rowCount() == 1
            assert window.project_table.item(0, 0).text() == "接口项目"
            rendered = []
            # 文档加载完成后，QWebChannel 仍需异步读取项目数据。
            while deadline < 12000:
                rendered.clear()
                workspace.page().runJavaScript("document.body.innerText", rendered.append)
                QTest.qWait(50)
                deadline += 50
                if rendered and "UI 示例项目" in rendered[0]:
                    break
            assert rendered and "UI 示例项目" in rendered[0], rendered
            assert "接口项目" not in rendered[0]
            QTest.qWait(200)
            window.grab().save(str(root / "ui-projects.png"))
            for width, height in ((1024, 640), (900, 600), (1280, 780)):
                window.resize(width, height)
                QTest.qWait(100)
                assert (window.width(), window.height()) == (width, height)
                assert int(window.winId()) == native_id
            api_button = next(button for button in window._nav_buttons[0]
                              if button.property("menuText") == "项目管理")
            for index in (0, 10, 11, 14, 10, 0):
                button = api_button if index == 0 else window._nav_buttons[index][0]
                window.menu_scroll.ensureWidgetVisible(button)
                QTest.mouseClick(button, Qt.LeftButton)
                QTest.qWait(100)
                assert window.pages.currentIndex() == (0 if index == 0 else 10)
                assert button.isChecked()
                assert window.current_project_id == api_id
                assert window.ui_automation_workspace is workspace
                assert int(window.winId()) == native_id
            window.go_to_page(15)
            QTest.qWait(100)
            assert window._nav_buttons[14][0].isChecked()
            assert int(window.winId()) == native_id
            assert observer.destroyed_surfaces == 0
            window.grab().save(str(root / "api-projects.png"))
            print("PASS: first click, rendered UI project, navigation isolation, stable native window")
        except BaseException as exc:
            errors.append(exc)
        finally:
            if workspace is not None:
                workspace.bridge._schedule_timer.stop()
            window.windowHandle().removeEventFilter(observer)
            window.close()
            app.processEvents()
        return 0

    bootstrap.build_main_window = build_window
    QApplication.exec = verify
    main.main()
    if errors:
        raise errors[0]


if __name__ == "__main__":
    _check_navigation(Path(sys.argv[1]))
