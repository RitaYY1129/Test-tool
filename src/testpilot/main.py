from __future__ import annotations

import sys
import logging


def main() -> int:
    try:
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import QSettings, Qt
        from PySide6.QtGui import QGuiApplication
    except ImportError:
        print('缺少 PySide6，请先运行: pip install -e ".[dev]"', file=sys.stderr)
        return 1

    from testpilot.app.bootstrap import build_main_window
    from testpilot.ui.theme import apply_theme

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("TestPilot AI")
    app.setOrganizationName("TestPilot")
    settings = QSettings()
    apply_theme(app, settings.value("ui/scale", 1.0))
    window = build_main_window()
    def handle_exception(exc_type, exc_value, traceback):
        logging.getLogger("testpilot").exception("未处理异常", exc_info=(exc_type, exc_value, traceback))
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.critical(window, "TestPilot AI", f"发生未处理异常：{exc_value}")
    sys.excepthook = handle_exception
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
