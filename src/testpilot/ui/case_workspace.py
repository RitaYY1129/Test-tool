from __future__ import annotations

import json
from functools import lru_cache

from PySide6.QtCore import QByteArray, QPointF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
    QSpinBox, QSplitter, QStyle, QStyleOptionButton, QStyledItemDelegate, QTabWidget, QTableWidget, QTextEdit, QToolButton,
    QTableWidgetItem, QTreeWidget, QVBoxLayout, QWidget,
)

from testpilot.common.security import redact


class CaseStatusIcon(QWidget):
    def __init__(self, status: str):
        super().__init__()
        self.status = status
        self.setFixedSize(20, 20)
        self.setToolTip({
            "passed": "通过", "failed": "失败", "error": "错误",
            "skipped": "跳过", "running": "运行中", "queued": "排队中",
        }.get(status, status))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self.status == "running":
            painter.setPen(QPen(QColor("#1677e8"), 2))
            painter.setBrush(QColor("#eaf3ff"))
            painter.drawArc(2, 2, 16, 16, 40 * 16, 280 * 16)
            return
        colors = {
            "passed": "#129565", "failed": "#e14b50", "error": "#e14b50",
            "skipped": "#e88a13", "queued": "#8495ae",
        }
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(colors.get(self.status, "#8495ae")))
        painter.drawEllipse(1, 1, 18, 18)
        pen = QPen(QColor("#ffffff"), 2)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        if self.status == "passed":
            painter.drawLine(5, 10, 8, 13)
            painter.drawLine(8, 13, 15, 6)
        elif self.status in {"failed", "error"}:
            painter.drawLine(6, 6, 14, 14)
            painter.drawLine(14, 6, 6, 14)
        elif self.status == "skipped":
            painter.drawLine(6, 10, 14, 10)
        else:
            painter.drawLine(10, 5, 10, 10)
            painter.drawLine(10, 10, 14, 12)


CASE_SCENARIOS = (
    ("正向场景", ("仅传必要字段", "覆盖枚举组合", "全部字段", "可选字段缺省", "语义合法", "其他正向"), (0, 1, 4)),
    ("参数与负向校验", ("缺失必填字段", "格式错误", "无效值", "非法枚举值", "类型错误", "Malformed JSON", "空字符串", "参数重复", "未知字段", "超长字段", "编码异常", "更多负向场景"), (0, 1, 2, 3, 4, 7)),
    ("边界值", ("极大值/极小值", "Null/零值/空值", "超出最大、最小边界值", "字符串过长、过短", "更多边界值场景", "分页起点", "分页终点", "精度边界", "数组长度", "日期边界"), (0, 1, 2, 3)),
    ("鉴权与权限", ("无 Token", "过期 Token", "权限不足", "越权访问", "角色切换", "匿名访问", "签名错误", "作用域不足", "租户隔离"), (0, 2)),
    ("安全性", ("脚本注入", "SQL 注入", "路径穿越", "敏感信息", "重放请求", "请求伪造", "参数污染"), (3,)),
    ("业务逻辑", ("状态流转", "重复提交", "前置条件", "数据一致性", "幂等操作", "业务冲突"), (0,)),
    ("幂等与并发", ("重复请求", "并发创建", "并发更新", "版本冲突", "并发读取"), (0,)),
    ("协议与响应", ("响应结构", "状态码", "Content-Type", "错误码"), ()),
    ("文件与数据", ("文件为空", "非法类型", "超大文件"), ()),
    ("性能与稳定性", ("响应耗时", "批量数据", "请求超时"), ()),
    ("兼容与可维护性", ("旧版字段", "新增字段", "版本兼容"), ()),
)



@lru_cache(maxsize=16)
def case_group_icon(kind: str) -> QIcon:
    paths = {
        "search": ("#8194ae", "<circle cx='10.8' cy='10.8' r='6.6'/><path d='m16 16 4.4 4.4'/>"),
        "all": ("#2878da", "<rect x='3.5' y='3.5' width='7' height='7' rx='1.4'/><rect x='13.5' y='3.5' width='7' height='7' rx='1.4'/><rect x='3.5' y='13.5' width='7' height='7' rx='1.4'/><rect x='13.5' y='13.5' width='7' height='7' rx='1.4'/>"),
        "draft": ("#d89729", "<circle cx='12' cy='12' r='8.5'/><path d='M12 7v5.3l3.4 2'/>"),
        "confirmed": ("#159668", "<circle cx='12' cy='12' r='8.5'/><path d='m8 12.1 2.7 2.7 5.4-5.7'/>"),
        "failed": ("#df615d", "<circle cx='12' cy='12' r='8.5'/><path d='M12 7.5v5.2M12 16.3h.01'/>"),
        "module": ("#54739b", "<path d='M3.5 7h6l2.2 2h8.8v10H3.5z'/><path d='M3.5 7V5h6l2.2 2'/>"),
        "tag": ("#54739b", "<path d='M12 3.5H5.2c-.9 0-1.7.8-1.7 1.7V12l8.7 8.5L20.5 12V5.2c0-.9-.8-1.7-1.7-1.7z'/><circle cx='16.2' cy='7.8' r='1'/>"),
        "endpoint": ("#7891af", "<circle cx='6' cy='12' r='2'/><circle cx='18' cy='7' r='2'/><circle cx='18' cy='17' r='2'/><path d='M8 12h3c4 0 3-5 5-5M11 12c4 0 3 5 5 5'/>"),
        "child_tag": ("#7891af", "<path d='M12 4H5v8l7 8 8-8V4z'/><circle cx='16.3' cy='7.7' r='1'/>"),
        "chevron": ("#8497b0", "<path d='m9 6 6 6-6 6'/>"),
    }
    color, path = paths[kind]
    svg = ("<svg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24'>"
           f"<g fill='none' stroke='{color}' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'>"
           + path + "</g></svg>")
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pixmap = QPixmap(24, 24)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()
    return QIcon(pixmap)


class CaseScenarioCheckBox(QCheckBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.isChecked():
            return
        option = QStyleOptionButton()
        self.initStyleOption(option)
        indicator = self.style().subElementRect(QStyle.SE_CheckBoxIndicator, option, self)
        left, top, width, height = indicator.x(), indicator.y(), indicator.width(), indicator.height()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor("#ffffff"), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if self.checkState() == Qt.PartiallyChecked:
            painter.drawLine(QPointF(left + width * .26, top + height * .52),
                             QPointF(left + width * .74, top + height * .52))
            painter.end()
            return
        painter.drawLine(QPointF(left + width * .25, top + height * .52),
                         QPointF(left + width * .43, top + height * .7))
        painter.drawLine(QPointF(left + width * .43, top + height * .7),
                         QPointF(left + width * .77, top + height * .32))
        painter.end()


class CasePageCheckBox(CaseScenarioCheckBox):
    def nextCheckState(self):
        self.setCheckState(Qt.Unchecked if self.checkState() == Qt.Checked else Qt.Checked)


class CasePageHeader(QHeaderView):
    checked_count_changed = Signal(int)

    def __init__(self, table: QTableWidget):
        super().__init__(Qt.Horizontal, table)
        self.table = table
        self.check_box = CasePageCheckBox(self.viewport())
        self.check_box.setObjectName("CasePageCheckBox")
        self.check_box.setAccessibleName("全选本页用例")
        self.check_box.setTristate(True)
        self.check_box.setCursor(Qt.PointingHandCursor)
        self.check_box.clicked.connect(self._toggle_page)
        self.geometriesChanged.connect(self._position_check_box)
        self.sectionResized.connect(self._position_check_box)
        table.horizontalScrollBar().valueChanged.connect(self._position_check_box)
        table.itemChanged.connect(self._sync_item)
        self.sync_selection()

    def _position_check_box(self, *_):
        style = self.check_box.style()
        width = style.pixelMetric(QStyle.PM_IndicatorWidth, None, self.check_box)
        height = style.pixelMetric(QStyle.PM_IndicatorHeight, None, self.check_box)
        left = self.sectionViewportPosition(0) + (self.sectionSize(0) - width) // 2
        top = (self.viewport().height() - height) // 2
        self.check_box.setGeometry(left, top, width, height)

    def _sync_item(self, item: QTableWidgetItem):
        if item.column() == 0:
            self.sync_selection()

    def sync_selection(self):
        total = self.table.rowCount()
        checked = sum(self.table.item(row, 0).checkState() == Qt.Checked for row in range(total))
        state = Qt.Unchecked
        if checked:
            state = Qt.Checked if checked == total else Qt.PartiallyChecked
        self.check_box.setEnabled(bool(total))
        self.check_box.setToolTip(
            "取消勾选本页用例" if state == Qt.Checked else "勾选本页所有用例"
        )
        self.check_box.setCheckState(state)
        self._position_check_box()
        self.checked_count_changed.emit(checked)

    def _toggle_page(self):
        state = self.check_box.checkState()
        with QSignalBlocker(self.table):
            for row in range(self.table.rowCount()):
                self.table.item(row, 0).setCheckState(state)
        self.sync_selection()


class CaseResultDialog(QDialog):
    def __init__(self, result: dict, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("CaseResultDialog")
        self.setWindowTitle("用例执行详情")
        self.setMinimumSize(520, 380)
        self.resize(760, 560)
        result = redact(result)
        raw = self._json(result)
        request = result.get("request") or {}
        assertions = [item for item in result.get("assertions") or [] if isinstance(item, dict)]
        status = result.get("status", "")
        status_text = {"passed": "通过", "failed": "失败", "error": "错误", "skipped": "跳过"}.get(
            status, str(status) or "未知状态"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 16)
        layout.setSpacing(12)
        heading = QHBoxLayout()
        heading.addWidget(self._text(str(result.get("name") or "未命名用例"), "CaseResultDialogTitle"), 1)
        heading.addWidget(CaseStatusIcon(status))
        heading.addWidget(self._text(status_text, "CaseResultDialogStatus"))
        layout.addLayout(heading)
        endpoint = " ".join(str(request[key]) for key in ("method", "path") if request.get(key))
        identity = [endpoint, str(result.get("module") or "")]
        if result.get("case_id") is not None:
            identity.append(f"用例 #{result['case_id']}")
        if any(identity):
            layout.addWidget(self._text("  /  ".join(filter(None, identity)), "CaseResultDialogMeta"))

        metrics = QFrame(objectName="CaseResultDialogMetrics")
        metrics_row = QHBoxLayout(metrics)
        metrics_row.setContentsMargins(14, 8, 14, 8)
        elapsed = result.get("elapsed_ms")
        passed = sum(item.get("passed") is True for item in assertions)
        metrics_row.addWidget(self._text(f"HTTP  {result.get('status_code') or '—'}", "CaseResultDialogMetric"))
        metrics_row.addWidget(self._text(f"耗时  {f'{elapsed} ms' if elapsed is not None else '—'}", "CaseResultDialogMetric"))
        assertion_count = f"{passed} / {len(assertions)} 通过" if assertions else "无"
        metrics_row.addWidget(self._text(f"断言  {assertion_count}", "CaseResultDialogMetric"))
        layout.addWidget(metrics)
        if result.get("error"):
            layout.addWidget(self._text(str(result["error"]), "CaseResultDialogError"))

        tabs = QTabWidget(objectName="CaseResultDialogTabs")
        tabs.addTab(self._assertions(assertions), "断言")
        tabs.addTab(self._payload(request, "没有记录请求数据"), "请求")
        response = {"状态码": result.get("status_code"), "响应头": result.get("response_headers"),
                    "响应体": result.get("response_body", result.get("body"))}
        tabs.addTab(self._payload(response if any(value is not None for value in response.values()) else None,
                                  "没有记录响应数据"), "响应")
        tabs.addTab(self._payload(result, ""), "原始结果")
        layout.addWidget(tabs, 1)

        footer = QHBoxLayout()
        footer.addStretch()
        copy_result = _button("复制完整结果", "CaseGhostButton", lambda: QApplication.clipboard().setText(raw))
        close = _button("关闭", "CasePrimaryButton", self.accept)
        close.setDefault(True)
        footer.addWidget(copy_result)
        footer.addWidget(close)
        layout.addLayout(footer)

    @staticmethod
    def _text(text: str, name: str) -> QLabel:
        label = QLabel(text, objectName=name)
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        return label

    @staticmethod
    def _json(value, *, indent=2) -> str:
        return json.dumps(value, ensure_ascii=False, indent=indent, default=str)

    def _payload(self, value, empty: str) -> QPlainTextEdit:
        view = QPlainTextEdit(objectName="CaseResultDialogPayload")
        view.setReadOnly(True)
        view.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        view.setPlainText(self._json(value) if value else empty)
        return view

    def _assertions(self, assertions: list[dict]) -> QWidget:
        if not assertions:
            label = self._text("本次执行没有断言记录", "CaseMutedLabel")
            label.setAlignment(Qt.AlignCenter)
            return label
        table = QTableWidget(len(assertions), 4, objectName="CaseResultDialogAssertions")
        table.setHorizontalHeaderLabels(["结果", "断言", "期望值", "实际值"])
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(32)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        table.setColumnWidth(0, 72)
        kinds = {"status_code": "HTTP 状态码", "response_time": "响应耗时", "json_path": "JSON 字段"}
        for row, item in enumerate(assertions):
            passed = item.get("passed")
            kind = str(item.get("type") or "断言")
            label = kinds.get(kind, kind)
            if item.get("path"):
                label = f"{label}  {item['path']}"
            values = (
                {True: "通过", False: "失败"}.get(passed, "—"), label,
                *(self._json(item[key], indent=None) if key in item else "—" for key in ("expected", "actual")),
            )
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                if column == 0 and isinstance(passed, bool):
                    cell.setForeground(QColor("#14754f" if passed else "#bd3543"))
                    cell.setTextAlignment(Qt.AlignCenter)
                table.setItem(row, column, cell)
        return table


class CaseGroupDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(option.rect.width(), 40)

    def paint(self, painter, option, index):
        painter.save()
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        painter.fillRect(option.rect, QColor("#eaf3ff" if selected else "#f7faff" if hovered else "#ffffff"))
        icon_rect = option.rect.adjusted(12, 0, 0, 0)
        icon_rect.setSize(QSize(21, 21))
        icon_rect.moveTop(option.rect.center().y() - 10)
        icon = index.data(Qt.DecorationRole)
        if isinstance(icon, QIcon):
            icon.paint(painter, icon_rect)
        count = index.data(Qt.UserRole + 1)
        key = index.data(Qt.UserRole)
        right_width = 42 if count is not None else 24 if key in {"module:", "tag:"} else 10
        text_rect = option.rect.adjusted(44, 0, -right_width, 0)
        font = QFont(option.font)
        font.setPointSize(10)
        font.setBold(selected)
        painter.setFont(font)
        painter.setPen(QColor("#1265cf" if selected else "#2d4668"))
        label = str(index.data(Qt.DisplayRole) or "")
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft,
                         painter.fontMetrics().elidedText(label, Qt.ElideRight, text_rect.width()))
        if count is not None:
            painter.setPen(QColor("#1265cf" if selected else "#6d82a0"))
            painter.drawText(option.rect.adjusted(0, 0, -12, 0), Qt.AlignVCenter | Qt.AlignRight, str(count))
        elif key in {"module:", "tag:"}:
            painter.save()
            painter.translate(option.rect.right() - 16, option.rect.center().y())
            if self.parent().itemFromIndex(index).isExpanded():
                painter.rotate(90)
            case_group_icon("chevron").paint(painter, -8, -8, 16, 16)
            painter.restore()
        painter.restore()


def _label(text: str, object_name: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName(object_name)
    return label


def _button(text: str, object_name: str, callback=None) -> QPushButton:
    button = QPushButton(text)
    button.setObjectName(object_name)
    if callback is not None:
        button.clicked.connect(callback)
    return button


def build_case_page(window, combo_type: type[QComboBox]) -> QWidget:
    page = QWidget(); page.setObjectName("CasePage")
    outer = QHBoxLayout(page); outer.setContentsMargins(0, 0, 0, 0); outer.setSpacing(0)
    main = QWidget(); main.setObjectName("CaseMainArea")
    layout = QVBoxLayout(main); layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(0)

    header = QFrame(); header.setObjectName("CaseHeader")
    header_layout = QHBoxLayout(header); header_layout.setContentsMargins(24, 17, 24, 6)
    header_layout.addWidget(_label("用例与回归", "PageTitle"))
    layout.addWidget(header)

    window.case_tabs = QTabWidget(); window.case_tabs.setObjectName("CaseWorkspaceTabs")
    window.case_tabs.addTab(_build_generation_view(window, combo_type), "用例库")
    window.case_tabs.addTab(_build_execution_view(window, combo_type), "执行任务")
    window.case_tabs.currentChanged.connect(window._case_tab_changed)
    layout.addWidget(window.case_tabs, 1)
    outer.addWidget(main, 1)
    window.case_generation_columns.removeWidget(window.case_drawer)
    window.case_drawer.setParent(None)
    outer.addWidget(window.case_drawer)
    window._case_drawer_open = False
    window._case_tab_changed(0)
    return page


def _build_generation_view(window, combo_type: type[QComboBox]) -> QWidget:
    page = QWidget(); page.setObjectName("CaseGenerateView")
    layout = QVBoxLayout(page); layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(0)

    scope = QFrame(); scope.setObjectName("CaseScopeBar")
    scope_layout = QHBoxLayout(scope); scope_layout.setContentsMargins(22, 9, 22, 9); scope_layout.setSpacing(9)
    window.case_project_selector = combo_type()
    window.case_project_selector.currentIndexChanged.connect(window.select_case_project)
    window.case_module_filter = combo_type()
    window.case_module_filter.setObjectName("CaseModuleFilter")
    window.case_module_filter.currentIndexChanged.connect(window.refresh_cases)
    window.case_environment_filter = combo_type()
    window.case_environment_filter.currentIndexChanged.connect(window._case_environment_selected)
    for caption, selector, width in (
        ("测试项目", window.case_project_selector, 140),
        ("接口模块", window.case_module_filter, 130),
        ("运行环境", window.case_environment_filter, 120),
    ):
        scope_layout.addWidget(_label(caption, "CaseFieldLabel"))
        selector.setFixedWidth(width)
        scope_layout.addWidget(selector)
    scope_layout.addStretch()
    history = _button("◷  历史生成", "CaseGhostButton", window._show_case_generation_history)
    open_drawer = _button("✧  AI 生成用例", "CasePrimaryButton", window._toggle_case_drawer)
    scope_layout.addWidget(history); scope_layout.addWidget(open_drawer)
    layout.addWidget(scope)

    workspace = QWidget(); workspace.setObjectName("CaseGenerateWorkspace")
    columns = QHBoxLayout(workspace); columns.setContentsMargins(0, 0, 0, 0); columns.setSpacing(0)

    groups = QFrame(); groups.setObjectName("CaseGroupPanel")
    groups.setFixedWidth(220)
    group_layout = QVBoxLayout(groups); group_layout.setContentsMargins(14, 17, 10, 12); group_layout.setSpacing(12)
    group_layout.addWidget(_label("用例分组", "CaseSectionTitle"))
    window.case_group_search = QLineEdit(); window.case_group_search.setObjectName("CaseGroupSearch")
    window.case_group_search.setPlaceholderText("搜索分组名称")
    window.case_group_search.addAction(case_group_icon("search"), QLineEdit.LeadingPosition)
    for button in window.case_group_search.findChildren(QToolButton):
        button.setIconSize(QSize(19, 19))
    window.case_group_search.textChanged.connect(window._filter_case_groups)
    group_layout.addWidget(window.case_group_search)
    window.case_group_tree = QTreeWidget(); window.case_group_tree.setObjectName("CaseGroupList")
    window.case_group_tree.setHeaderHidden(True)
    window.case_group_tree.setRootIsDecorated(False)
    window.case_group_tree.setIndentation(14)
    window.case_group_tree.setItemDelegate(CaseGroupDelegate(window.case_group_tree))
    window.case_group_tree.currentItemChanged.connect(window._case_group_changed)
    window.case_group_tree.itemPressed.connect(window._case_group_clicked)
    group_layout.addWidget(window.case_group_tree, 1)
    columns.addWidget(groups)

    center = QFrame(); center.setObjectName("CaseGeneratePanel")
    center_layout = QVBoxLayout(center); center_layout.setContentsMargins(14, 14, 14, 12); center_layout.setSpacing(10)
    heading = QHBoxLayout()
    heading.addWidget(_label("用例列表", "CaseSectionTitle"))
    window.case_generation_count = _label("共 0 条", "CaseMutedLabel")
    heading.addWidget(window.case_generation_count); heading.addStretch()
    center_layout.addLayout(heading)
    banner = QFrame(); banner.setObjectName("CaseRequirementBanner")
    banner_layout = QHBoxLayout(banner); banner_layout.setContentsMargins(10, 8, 10, 8)
    window.case_requirement_summary = _label("本次要求：选择场景并输入补充要求", "CaseMutedLabel")
    banner_layout.addWidget(window.case_requirement_summary, 1)
    banner_layout.addWidget(_button("查看完整要求", "CaseLinkButton", window._toggle_case_drawer))
    center_layout.addWidget(banner)

    toolbar = QFrame(); toolbar.setObjectName("CaseCaseToolbar")
    tools = QHBoxLayout(toolbar); tools.setContentsMargins(0, 0, 0, 0); tools.setSpacing(7)
    window.case_search = QLineEdit(); window.case_search.setPlaceholderText("搜索用例名称或接口路径")
    window.case_search.textChanged.connect(window._reset_case_page)
    window.case_review_status = combo_type(); window.case_review_status.addItems(["全部状态", "待审核", "已确认", "已归档"])
    window.case_review_status.currentIndexChanged.connect(window._reset_case_page)
    window.case_priority_filter = combo_type(); window.case_priority_filter.addItems(["优先级", "P0", "P1", "P2", "P3"])
    window.case_priority_filter.currentIndexChanged.connect(window._reset_case_page)
    window.case_risk_filter = combo_type(); window.case_risk_filter.addItems(["风险", "高风险", "中风险", "低风险"])
    window.case_risk_filter.currentIndexChanged.connect(window._reset_case_page)
    window.case_search.setMinimumWidth(180)
    tools.addWidget(window.case_search, 1)
    for control in (window.case_review_status, window.case_priority_filter, window.case_risk_filter):
        tools.addWidget(control)
    tools.addWidget(_button("批量确认", "CaseGhostButton", window.confirm_cases))
    tools.addWidget(_button("批量删除", "CaseGhostButton", window.delete_checked_cases))
    window.case_library_run = _button("▶  运行已确认用例", "CasePrimaryButton", window._run_cases_from_library)
    tools.addWidget(window.case_library_run)
    center_layout.addWidget(toolbar)

    window.case_table = QTableWidget(0, 8); window.case_table.setObjectName("CaseReviewTable")
    header = CasePageHeader(window.case_table)
    header.checked_count_changed.connect(window._update_case_library_run_label)
    window.case_table.setHorizontalHeader(header)
    window.style_checkable_view(window.case_table)
    window.case_table.setHorizontalHeaderLabels(["", "ID", "用例名称 / 接口路径", "类型", "优先级", "状态", "最近执行", "操作"])
    window.case_table.setSelectionBehavior(QTableWidget.SelectRows)
    window.case_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    window.case_table.verticalHeader().hide()
    window.case_table.setShowGrid(True)
    window.case_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
    for column, width in ((0, 30), (1, 44), (3, 52), (4, 58), (5, 80), (6, 95), (7, 95)):
        window.case_table.setColumnWidth(column, width)
    center_layout.addWidget(window.case_table, 1)

    pagination = QFrame(); pagination.setObjectName("CasePagination")
    page_layout = QHBoxLayout(pagination); page_layout.setContentsMargins(0, 0, 0, 0)
    window.case_page_count = _label("共 0 条", "CaseMutedLabel")
    window.case_previous_page = _button("‹", "CasePageButton", lambda: window._change_case_page(-1))
    window.case_page_label = _label("1", "CasePageCurrent")
    window.case_next_page = _button("›", "CasePageButton", lambda: window._change_case_page(1))
    window.case_page_size = combo_type()
    for amount in (10, 20, 50):
        window.case_page_size.addItem(f"{amount} 条/页", amount)
    window.case_page_size.currentIndexChanged.connect(window._reset_case_page)
    page_layout.addWidget(window.case_page_count); page_layout.addStretch()
    for control in (window.case_previous_page, window.case_page_label, window.case_next_page, window.case_page_size):
        page_layout.addWidget(control)
    center_layout.addWidget(pagination)
    window.case_plan_output = QTextEdit(); window.case_plan_output.setObjectName("CasePlanOutput")
    window.case_plan_output.setReadOnly(True); window.case_plan_output.setVisible(False)
    window.case_plan_output.setMaximumHeight(110)
    center_layout.addWidget(window.case_plan_output)
    columns.addWidget(center, 1)

    drawer = QFrame(); drawer.setObjectName("CaseGenerationDrawer")
    drawer.setFixedWidth(525)
    drawer_layout = QVBoxLayout(drawer); drawer_layout.setContentsMargins(0, 0, 0, 0); drawer_layout.setSpacing(0)
    drawer_header = QFrame(); drawer_header.setObjectName("CaseDrawerHeader")
    header_layout = QVBoxLayout(drawer_header); header_layout.setContentsMargins(18, 14, 14, 8)
    title_row = QHBoxLayout()
    title_row.addWidget(_label("AI 生成单接口用例", "CaseDrawerTitle"), 1)
    title_row.addWidget(_button("×", "CaseIconButton", window._toggle_case_drawer))
    header_layout.addLayout(title_row)
    count_row = QHBoxLayout()
    window.case_drawer_hint = _label("AI 根据接口定义推荐生成场景", "CaseMutedLabel")
    window.case_drawer_selected = _label("已选 0 / 0", "CaseMutedLabel")
    count_row.addWidget(window.case_drawer_hint, 1); count_row.addWidget(window.case_drawer_selected)
    count_row.addWidget(_button("仅看已选", "CaseLinkButton", window._toggle_selected_scenarios))
    count_row.addWidget(_button("恢复默认", "CaseLinkButton", window._reset_case_scenarios))
    header_layout.addLayout(count_row)
    drawer_layout.addWidget(drawer_header)

    scroll = QScrollArea(); scroll.setObjectName("CaseDrawerSections"); scroll.setWidgetResizable(True)
    body = QWidget(); body_layout = QVBoxLayout(body); body_layout.setContentsMargins(16, 4, 16, 4); body_layout.setSpacing(0)
    window.case_scenario_checks = {}
    window.case_scenario_bodies = {}
    window.case_scenario_headers = {}
    for index, (category, names, selected) in enumerate(CASE_SCENARIOS):
        section = QFrame(); section.setObjectName("CaseDrawerSection")
        section_layout = QVBoxLayout(section); section_layout.setContentsMargins(0, 6, 0, 5); section_layout.setSpacing(3)
        heading_row = QHBoxLayout()
        toggle = QToolButton(); toggle.setObjectName("CaseDrawerSectionToggle")
        toggle.setText("▾" if index < 3 else "›")
        toggle.setCheckable(True); toggle.setChecked(index < 3)
        heading_row.addWidget(toggle)
        label = _label(category, "CaseDrawerSectionTitle"); heading_row.addWidget(label)
        count = _label("0/0", "CaseMutedLabel"); heading_row.addWidget(count)
        heading_row.addStretch(); section_layout.addLayout(heading_row)
        options_widget = QWidget(); options_layout = QGridLayout(options_widget)
        options_layout.setContentsMargins(24, 1, 0, 0); options_layout.setHorizontalSpacing(7); options_layout.setVerticalSpacing(3)
        checks = []
        for option_index, name in enumerate(names):
            option = CaseScenarioCheckBox(name); option.setObjectName("CaseDrawerOption")
            option.setChecked(option_index in selected)
            option.stateChanged.connect(window._update_case_scenario_count)
            options_layout.addWidget(option, option_index // 2, option_index % 2)
            checks.append(option)
        options_widget.setVisible(index < 3)
        toggle.toggled.connect(options_widget.setVisible)
        toggle.toggled.connect(lambda checked, button=toggle: button.setText("▾" if checked else "›"))
        section_layout.addWidget(options_widget)
        window.case_scenario_checks[category] = checks
        window.case_scenario_bodies[category] = options_widget
        window.case_scenario_headers[category] = count
        body_layout.addWidget(section)
    body_layout.addStretch(); scroll.setWidget(body); drawer_layout.addWidget(scroll, 1)

    footer = QFrame(); footer.setObjectName("CaseDrawerFooter")
    footer_layout = QVBoxLayout(footer); footer_layout.setContentsMargins(16, 10, 16, 12); footer_layout.setSpacing(7)
    footer_layout.addWidget(_label("补充要求（可选）", "CaseDrawerSectionTitle"))
    window.instruction = QTextEdit(); window.instruction.setObjectName("CaseInstruction")
    window.instruction.setPlaceholderText("输入业务规则、特殊校验点或不需要生成的场景")
    window.instruction.setMaximumHeight(58)
    window.instruction.textChanged.connect(window._case_instruction_changed)
    footer_layout.addWidget(window.instruction)
    attach_row = QHBoxLayout()
    window.case_attachment_button = _button("♧  上传图片", "CaseLinkButton", window._attach_case_requirement)
    window.case_attachment_label = _label("", "CaseMutedLabel")
    window.case_requirement_counter = _label("0/500", "CaseMutedLabel")
    attach_row.addWidget(window.case_attachment_button); attach_row.addWidget(window.case_attachment_label, 1)
    attach_row.addWidget(window.case_requirement_counter); footer_layout.addLayout(attach_row)
    window.case_generation_options = _button("用例数：自动  ·  优先级：自动  ·  简体中文  ·  兼容 API    ›", "CaseGenerationOptions", window._show_case_generation_options)
    footer_layout.addWidget(window.case_generation_options)
    actions = QHBoxLayout()
    actions.addWidget(_button("保存要求", "CaseGhostButton", window._save_case_requirement), 1)
    window.case_drawer_generate = _button("生成候选用例", "CasePrimaryButton", window.generate_test_cases)
    actions.addWidget(window.case_drawer_generate, 2)
    footer_layout.addLayout(actions)
    footer_layout.addWidget(_label("生成后先审核名称与描述，再生成完整请求参数和断言", "CaseDrawerFootnote"))
    drawer_layout.addWidget(footer)
    window.case_drawer = drawer
    columns.addWidget(drawer)
    window.case_generation_columns = columns
    layout.addWidget(workspace, 1)
    window._update_case_scenario_count()
    page.setMinimumWidth(990)
    scroll = QScrollArea(); scroll.setObjectName("CaseGenerateScroll")
    scroll.setWidgetResizable(True); scroll.setWidget(page)
    return scroll


def _result_table() -> QTableWidget:
    table = QTableWidget(0, 8); table.setObjectName("CaseResultTable")
    table.setHorizontalHeaderLabels(["", "状态", "用例名称 / 接口", "HTTP 结果", "断言", "耗时", "重试", "操作"])
    table.setSelectionBehavior(QTableWidget.SelectRows)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.verticalHeader().hide(); table.setShowGrid(True)
    table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
    for column, width in ((0, 34), (1, 66), (3, 85), (4, 74), (5, 80), (6, 58), (7, 86)):
        table.setColumnWidth(column, width)
    return table


def _build_execution_view(window, combo_type: type[QComboBox]) -> QWidget:
    page = QWidget(); page.setObjectName("CaseExecutionView")
    layout = QVBoxLayout(page); layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(0)
    window.max_workers = QSpinBox(page)
    window.max_workers.setRange(1, 32)
    window.max_workers.setValue(4)
    window.max_workers.hide()

    scope = QFrame(); scope.setObjectName("CaseScopeBar")
    scope_layout = QHBoxLayout(scope); scope_layout.setContentsMargins(22, 9, 22, 9); scope_layout.setSpacing(9)
    window.case_run_project_selector = combo_type()
    window.case_run_project_selector.currentIndexChanged.connect(window.select_case_run_project)
    window.case_run_environment_filter = combo_type()
    window.case_run_environment_filter.currentIndexChanged.connect(window._case_environment_selected)
    window.case_run_status_filter = combo_type()
    window.case_run_status_filter.addItem("全部状态", "")
    for caption, value in (("运行中", "running"), ("已完成", "completed"), ("失败", "failed"), ("已停止", "stopped")):
        window.case_run_status_filter.addItem(caption, value)
    window.case_run_status_filter.currentIndexChanged.connect(window.refresh_case_runs)
    window.case_run_global_search = QLineEdit()
    window.case_run_global_search.setPlaceholderText("搜索任务、运行ID或用例")
    window.case_run_global_search.textChanged.connect(window.refresh_case_runs)
    scope_layout.addWidget(_label("项目：", "CaseFieldLabel"))
    scope_layout.addWidget(window.case_run_project_selector, 1)
    scope_layout.addWidget(_label("运行环境：", "CaseFieldLabel"))
    scope_layout.addWidget(window.case_run_environment_filter, 1)
    scope_layout.addWidget(_label("状态：", "CaseFieldLabel"))
    scope_layout.addWidget(window.case_run_status_filter)
    scope_layout.addWidget(window.case_run_global_search, 2)
    scope_layout.addWidget(_button("⇩  导出报告", "CaseGhostButton", lambda: window.go_to_page(4)))
    scope_layout.addWidget(_button("⊕  新建执行", "CasePrimaryButton", window._new_case_run))
    layout.addWidget(scope)

    workspace = QSplitter(Qt.Horizontal); workspace.setObjectName("CaseExecutionWorkspace")
    history = QFrame(); history.setObjectName("CaseHistoryPanel")
    history.setMinimumWidth(300); history.setMaximumWidth(370)
    history_layout = QVBoxLayout(history); history_layout.setContentsMargins(14, 12, 12, 10); history_layout.setSpacing(9)
    heading = QHBoxLayout()
    heading.addWidget(_label("运行历史", "CaseSectionTitle"), 1)
    heading.addWidget(_button("批量删除", "CaseGhostButton", window.delete_checked_case_runs))
    heading.addWidget(_button("＋  新建执行", "CaseGhostButton", window._new_case_run))
    history_layout.addLayout(heading)
    search_row = QHBoxLayout()
    window.case_run_search = QLineEdit(); window.case_run_search.setPlaceholderText("搜索任务名称或运行ID")
    window.case_run_search.textChanged.connect(window.refresh_case_runs)
    search_row.addWidget(window.case_run_search, 1)
    filter_button = _button("⚲", "CaseIconButton", lambda: window.case_run_status_filter.showPopup())
    search_row.addWidget(filter_button)
    history_layout.addLayout(search_row)
    window.case_run_history = QTreeWidget(); window.case_run_history.setObjectName("CaseRunHistory")
    window.style_checkable_view(window.case_run_history)
    window.case_run_history.setColumnCount(2)
    window.case_run_history.setColumnWidth(0, 54)
    window.case_run_history.header().setStretchLastSection(True)
    window.case_run_history.setHeaderHidden(True)
    window.case_run_history.currentItemChanged.connect(window._show_selected_case_run)
    history_layout.addWidget(window.case_run_history, 1)
    workspace.addWidget(history)

    detail = QFrame(); detail.setObjectName("CaseResultPanel")
    detail_layout = QVBoxLayout(detail); detail_layout.setContentsMargins(16, 11, 16, 10); detail_layout.setSpacing(7)
    title_row = QHBoxLayout(); title_row.setSpacing(8)
    window.case_run_title = _label("选择运行任务查看结果", "CaseRunTitle")
    window.case_run_identifier = _label("", "CaseMutedLabel")
    window.case_run_status_badge = _label("", "CaseRunStatus")
    window.case_run_status_badge.hide()
    title_row.addWidget(window.case_run_title); title_row.addWidget(window.case_run_identifier)
    title_row.addWidget(window.case_run_status_badge); title_row.addStretch()
    window.case_stop_button = _button("■  停止任务", "CaseGhostButton", window.stop_run)
    title_row.addWidget(window.case_stop_button)
    window.case_run_more_button = _button("更多  ▾", "CaseGhostButton", window._show_case_run_actions)
    title_row.addWidget(window.case_run_more_button)
    window.case_run_rerun_button = _button("◯  重跑", "CaseGhostButton", window._rerun_selected_case_run)
    title_row.addWidget(window.case_run_rerun_button)
    detail_layout.addLayout(title_row)
    window.case_run_meta = _label("选择左侧任务查看执行数据", "CaseRunMeta")
    detail_layout.addWidget(window.case_run_meta)

    metrics = QFrame(); metrics.setObjectName("CaseMetrics")
    metrics_layout = QHBoxLayout(metrics); metrics_layout.setContentsMargins(0, 8, 0, 8); metrics_layout.setSpacing(12)
    progress_box = QWidget(); progress_layout = QVBoxLayout(progress_box)
    progress_layout.setContentsMargins(0, 0, 0, 0); progress_layout.setSpacing(4)
    progress_heading = QHBoxLayout()
    window.case_run_count = _label("已执行  0 / 0", "CaseRunCount")
    window.case_run_percent = _label("0%", "CaseMutedLabel")
    progress_heading.addWidget(window.case_run_count); progress_heading.addStretch()
    progress_heading.addWidget(window.case_run_percent)
    progress_layout.addLayout(progress_heading)
    window.run_progress = QProgressBar(); window.run_progress.setObjectName("CaseRunProgress")
    window.run_progress.setRange(0, 100); window.run_progress.setTextVisible(False)
    progress_layout.addWidget(window.run_progress)
    metrics_layout.addWidget(progress_box, 3)
    window.case_run_stats = {}
    for key, caption in (("passed", "通过"), ("failed", "失败"), ("skipped", "跳过"), ("pending", "待执行")):
        metric = QWidget(); metric.setObjectName("CaseMetric")
        metric_layout = QVBoxLayout(metric); metric_layout.setContentsMargins(8, 0, 8, 0)
        metric_layout.setSpacing(2)
        metric_layout.addWidget(_label(caption, "CaseMetricLabel"))
        value = _label("0", "CaseStat" + key.title())
        window.case_run_stats[key] = value; metric_layout.addWidget(value)
        metrics_layout.addWidget(metric, 1)
    for key, caption in (("duration", "执行时长"), ("average", "平均响应")):
        metric = QWidget(); metric.setObjectName("CaseMetric")
        metric_layout = QVBoxLayout(metric); metric_layout.setContentsMargins(8, 0, 8, 0)
        metric_layout.setSpacing(2)
        metric_layout.addWidget(_label(caption, "CaseMetricLabel"))
        value = _label("—", "CaseMetricValue")
        setattr(window, "case_run_" + key, value); metric_layout.addWidget(value)
        metrics_layout.addWidget(metric, 1)
    detail_layout.addWidget(metrics)

    window.case_result_tabs = QTabWidget(); window.case_result_tabs.setObjectName("CaseResultTabs")
    results_page = QWidget(); results_layout = QVBoxLayout(results_page)
    results_layout.setContentsMargins(0, 8, 0, 0); results_layout.setSpacing(7)
    filters = QFrame(); filters.setObjectName("CaseResultFilters")
    filters_layout = QHBoxLayout(filters); filters_layout.setContentsMargins(0, 0, 0, 0); filters_layout.setSpacing(7)
    window.case_result_search = QLineEdit(); window.case_result_search.setPlaceholderText("搜索用例名称、接口或状态")
    window.case_result_search.textChanged.connect(window._refresh_case_result_table)
    window.case_result_status = combo_type()
    window.case_result_status.addItem("状态", "")
    for caption, value in (("通过", "passed"), ("失败", "failed"), ("错误", "error"), ("跳过", "skipped")):
        window.case_result_status.addItem(caption, value)
    window.case_result_status.currentIndexChanged.connect(window._refresh_case_result_table)
    window.case_result_priority = combo_type()
    for caption in ("优先级", "P0", "P1", "P2", "P3"):
        window.case_result_priority.addItem(caption)
    window.case_result_priority.currentIndexChanged.connect(window._refresh_case_result_table)
    window.case_result_risk = combo_type()
    for caption in ("风险", "高风险", "中风险", "低风险"):
        window.case_result_risk.addItem(caption)
    window.case_result_risk.currentIndexChanged.connect(window._refresh_case_result_table)
    window.case_result_group = QCheckBox("按接口分组"); window.case_result_group.setObjectName("CaseResultGroup")
    window.case_result_group.stateChanged.connect(window._refresh_case_result_table)
    window.case_result_abnormal = QCheckBox("仅看异常")
    window.case_result_abnormal.stateChanged.connect(window._refresh_case_result_table)
    filters_layout.addWidget(window.case_result_search, 1)
    for control in (window.case_result_status, window.case_result_priority, window.case_result_risk,
                    window.case_result_group, window.case_result_abnormal):
        filters_layout.addWidget(control)
    results_layout.addWidget(filters)
    window.case_result_table = _result_table()
    window.style_checkable_view(window.case_result_table)
    window.case_result_table.cellClicked.connect(window._case_result_cell_clicked)
    results_layout.addWidget(window.case_result_table, 1)
    pagination = QFrame(); pagination.setObjectName("CasePagination")
    page_layout = QHBoxLayout(pagination); page_layout.setContentsMargins(0, 0, 0, 0)
    window.case_console_button = _button("›  控制台与实时日志", "CaseConsoleButton", lambda: window.case_result_tabs.setCurrentIndex(2))
    window.case_console_status = _label("", "CaseMutedLabel")
    window.case_result_count = _label("共 0 条", "CaseMutedLabel")
    window.case_result_previous = _button("‹", "CasePageButton", lambda: window._change_case_result_page(-1))
    window.case_result_page_label = _label("1", "CasePageCurrent")
    window.case_result_next = _button("›", "CasePageButton", lambda: window._change_case_result_page(1))
    window.case_result_page_size = combo_type()
    for amount in (10, 20, 50):
        window.case_result_page_size.addItem(f"{amount} 条/页", amount)
    window.case_result_page_size.currentIndexChanged.connect(window._reset_case_result_page)
    page_layout.addWidget(window.case_console_button); page_layout.addWidget(window.case_console_status, 1)
    page_layout.addWidget(window.case_result_count)
    for control in (window.case_result_previous, window.case_result_page_label,
                    window.case_result_next, window.case_result_page_size):
        page_layout.addWidget(control)
    results_layout.addWidget(pagination)
    window.case_result_tabs.addTab(results_page, "用例结果")

    failed_page = QWidget(); failed_layout = QVBoxLayout(failed_page)
    failed_layout.setContentsMargins(0, 8, 0, 0)
    window.case_failed_table = _result_table()
    window.style_checkable_view(window.case_failed_table)
    window.case_failed_table.cellClicked.connect(window._case_result_cell_clicked)
    failed_layout.addWidget(window.case_failed_table)
    window.case_result_tabs.addTab(failed_page, "失败项")
    window.run_output = QTextEdit(); window.run_output.setReadOnly(True); window.run_output.setObjectName("CaseRunLog")
    window.case_result_tabs.addTab(window.run_output, "实时日志")
    window.case_config_view = QTextEdit(); window.case_config_view.setReadOnly(True)
    window.case_config_view.setObjectName("CaseRunConfig")
    window.case_result_tabs.addTab(window.case_config_view, "运行配置")
    window.case_result_tabs.currentChanged.connect(window._case_result_tab_changed)
    detail_layout.addWidget(window.case_result_tabs, 1)
    workspace.addWidget(detail)
    workspace.setStretchFactor(0, 0); workspace.setStretchFactor(1, 1)
    workspace.setSizes([350, 1100])
    layout.addWidget(workspace, 1)
    page.setMinimumWidth(1160)
    scroll = QScrollArea(); scroll.setObjectName("CaseExecutionScroll")
    scroll.setWidgetResizable(True); scroll.setWidget(page)
    return scroll
