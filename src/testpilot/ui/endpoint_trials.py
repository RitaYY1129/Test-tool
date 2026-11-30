from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel,
    QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from testpilot.common.security import redact


class EndpointTrialDialog(QDialog):
    def __init__(self, parent, cases, make_worker, save_drafts, *, choose_template=None):
        super().__init__(parent)
        self.setObjectName("EndpointTrialDialog")
        self.cases = cases
        self.make_worker = make_worker
        self.save_drafts = save_drafts
        self.choose_template = choose_template
        self.worker = None
        self.results = {}
        self.setWindowTitle("准备数据并试跑")
        self.resize(820, 600)
        layout = QVBoxLayout(self)
        hint = QLabel("基于当前请求和接口定义生成 Query、Body 参数变体。勾选要试跑的行，可修改期望状态并添加 JSON 字段断言。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        data_actions = QHBoxLayout()
        self.template_button = QPushButton("使用数据模板")
        self.template_button.clicked.connect(self._use_template)
        self.template_button.setVisible(choose_template is not None)
        self.template_label = QLabel("当前请求")
        self.template_label.setTextFormat(Qt.PlainText)
        data_actions.addWidget(self.template_button)
        data_actions.addWidget(self.template_label, 1)
        layout.addLayout(data_actions)
        self.table = QTableWidget(len(cases), 7)
        self.table.setObjectName("EndpointTrialTable")
        self.table.setHorizontalHeaderLabels(["选择", "数据场景", "期望 HTTP", "JSON 路径", "字段期望", "实际 HTTP", "最近结果"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        for column, width in ((0, 54), (2, 92), (3, 108), (4, 92), (5, 82), (6, 86)):
            self.table.setColumnWidth(column, width)
        self.table.currentCellChanged.connect(self._show_details)
        layout.addWidget(self.table, 3)
        self.details = QPlainTextEdit()
        self.details.setObjectName("EndpointTrialDetails")
        self.details.setReadOnly(True)
        layout.addWidget(self.details, 2)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.close_button = QPushButton("关闭")
        self.close_button.clicked.connect(self.reject)
        self.save_button = QPushButton("保存为草稿")
        self.save_button.clicked.connect(self._save)
        self.run_button = QPushButton("试跑选中数据")
        self.run_button.setProperty("primary", True)
        self.run_button.clicked.connect(self._run)
        actions.addStretch()
        for button in (self.close_button, self.save_button, self.run_button):
            actions.addWidget(button)
        layout.addLayout(actions)
        self._set_cases(cases)

    def _set_cases(self, cases):
        self.table.blockSignals(True)
        self.table.clearContents()
        self.table.setRowCount(len(cases))
        self.cases = cases
        self.results.clear()
        for row, case in enumerate(cases):
            expected = case["assertions"][0]["expected"]
            if isinstance(expected, list):
                expected = "400, 422"
            label = case["name"].split(" - ", 1)[-1]
            for column, value in enumerate(("", label, str(expected), "", "", "—", "待运行")):
                item = QTableWidgetItem(value)
                if column not in {2, 3, 4}:
                    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if column == 3:
                    item.setToolTip("例如 $.data.status")
                elif column == 4:
                    item.setToolTip('支持 JSON 值。文本可直接填写，空字符串用 ""。')
                if column == 0:
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    item.setCheckState(Qt.Checked if row == 0 else Qt.Unchecked)
                self.table.setItem(row, column, item)
        self.table.blockSignals(False)
        self.table.selectRow(0)
        self._show_details(0)

    def _use_template(self):
        if self.choose_template is None:
            return
        try:
            selected = self.choose_template()
        except (ValueError, TypeError) as exc:
            self.status.setText(str(exc))
            return
        if selected is not None:
            cases, label = selected
            self._set_cases(cases)
            self.template_label.setText(label)
            self.status.setText("数据已应用，检查参数与期望后即可试跑。")

    def reject(self):
        if self.worker is None:
            super().reject()

    def _checked_cases(self):
        selected = []
        for row, case in enumerate(self.cases):
            if self.table.item(row, 0).checkState() != Qt.Checked:
                continue
            values = [value.strip() for value in self.table.item(row, 2).text().split(",")]
            if any(not (value.isascii() and value.isdigit() and 100 <= int(value) <= 599) for value in values):
                raise ValueError(f"第 {row + 1} 行的期望状态需填写 HTTP 状态码，多个状态码用逗号分隔。")
            codes = [int(value) for value in values]
            assertion = {"type": "status_code", "operator": "equals", "expected": codes[0]}
            if len(codes) > 1:
                assertion.update(operator="in", expected=codes)
            assertions = [assertion]
            path = self.table.item(row, 3).text().strip()
            expected_value = self.table.item(row, 4).text().strip()
            if path or expected_value:
                if not path or not expected_value:
                    raise ValueError(f"第 {row + 1} 行需同时填写 JSON 路径和字段期望。")
                try:
                    expected_value = json.loads(expected_value)
                except json.JSONDecodeError:
                    pass
                assertions.append({"type": "json_path", "path": path, "operator": "equals", "expected": expected_value})
            selected.append({**case, "assertions": assertions})
        if not selected:
            raise ValueError("请勾选至少一组数据。")
        return selected

    def _show_details(self, row, *_):
        if row < 0:
            self.details.clear()
            return
        case = self.cases[row]
        request = case["request"]
        preview = {key: request[key] for key in ("method", "path", "query", "body") if request.get(key) is not None}
        if request.get("path_parameters"):
            preview["path_parameters"] = request["path_parameters"]
        result = self.results.get(case["id"])
        if result is not None:
            preview["执行结果"] = {key: result[key] for key in ("assertions", "error", "elapsed_ms", "response_body") if key in result}
        self.details.setPlainText(json.dumps(redact(preview), ensure_ascii=False, indent=2, default=str))

    def _save(self):
        try:
            count = self.save_drafts(self._checked_cases())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.status.setText(f"已保存 {count} 条草稿，可在用例与回归中继续审核。")

    def _run(self):
        try:
            cases = self._checked_cases()
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if any(item["request"]["method"] not in {"GET", "HEAD", "OPTIONS"} for item in cases):
            if not self.parent()._confirm_action(
                "确认试跑", f"将向当前测试环境发送 {len(cases)} 条可能修改数据的请求，是否继续？"
            ):
                return
        try:
            self.worker = self.make_worker([{**case, "review_status": "confirmed"} for case in cases])
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.worker.signals.completed.connect(self._completed)
        self.worker.signals.failed.connect(self._failed)
        for widget in (self.close_button, self.save_button, self.run_button, self.template_button, self.table):
            widget.setEnabled(False)
        self.status.setText(f"正在试跑 {len(cases)} 组数据…")
        self.parent()._ai_thread_pool.start(self.worker)

    def _completed(self, results, summary):
        self.results.update((result["case_id"], result) for result in results)
        for row, case in enumerate(self.cases):
            result = self.results.get(case["id"])
            if result is not None:
                self.table.item(row, 5).setText(str(result.get("status_code") or "—"))
                status = {"passed": "通过", "failed": "失败", "error": "请求出错", "skipped": "跳过"}
                self.table.item(row, 6).setText(status.get(result["status"], result["status"]))
        self._finish(f"试跑结束，通过 {summary['passed']} 组，失败或出错 {summary['failed'] + summary['error']} 组。")

    def _failed(self, error):
        self._finish(f"试跑出错：{error}")

    def _finish(self, message):
        self.worker = None
        for widget in (self.close_button, self.save_button, self.run_button, self.template_button, self.table):
            widget.setEnabled(True)
        self.status.setText(message)
        self._show_details(self.table.currentRow())
