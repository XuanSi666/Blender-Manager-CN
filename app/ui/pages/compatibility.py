"""兼容性测试页：多版本矩阵、批量测试与历史记录。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QCursor
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QLineEdit, QMenu,
                               QPushButton, QTableWidget, QTableWidgetItem,
                               QTabWidget, QVBoxLayout, QWidget)

from app.context import AppContext
from app.ui.message_box import QMessageBox
from app.core import version_matrix
from app.models import (STATUS_COLORS, STATUS_ERROR, STATUS_FAILED, STATUS_LABELS,
                        STATUS_SUCCESS, STATUS_UNTESTED, TestResult, format_time)
from app.ui.pages import BasePage
from app.ui.widgets import (QComboBox, NoFocusDelegate, SectionTitle, make_item, muted, setup_table,
                            status_item)
from app.workers.tasks import FunctionWorker


class CompatibilityPage(BasePage):
    def __init__(self, ctx: AppContext, window):
        super().__init__(ctx, window)
        self._matrix_addons = []
        self._matrix_cells = []
        self._fill_key = None
        self._records_key = None
        self._matrix_pending = None
        self._matrix_worker: FunctionWorker | None = None
        self._matrix_timer = QTimer(self)
        self._matrix_timer.setSingleShot(True)
        self._matrix_timer.timeout.connect(self._start_matrix_job)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        header = QHBoxLayout()
        header.addWidget(SectionTitle("多版本兼容检测"))
        header.addStretch()
        self.test_selected = QPushButton("测试选中插件（单版本）")
        self.test_selected.setToolTip("只检测勾选的插件，并在当前 Blender 版本中测试")
        self.test_selected.clicked.connect(lambda: self.test_selected_addons(all_versions=False))
        self.test_every = QPushButton("测试选中插件（全版本）")
        self.test_every.setObjectName("ghost")
        self.test_every.setToolTip("只检测勾选的插件；只测试该插件实际安装的版本")
        self.test_every.clicked.connect(lambda: self.test_selected_addons(all_versions=True))
        self.retest = QPushButton("重测失败/异常")
        self.retest.setObjectName("ghost")
        self.retest.clicked.connect(self.retest_failed)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setObjectName("ghost")
        self.refresh_button.clicked.connect(self.refresh)
        for button in (self.test_selected, self.test_every, self.retest, self.refresh_button):
            header.addWidget(button)
        layout.addLayout(header)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        matrix_page = QWidget()
        matrix_layout = QVBoxLayout(matrix_page)
        matrix_layout.setContentsMargins(12, 10, 12, 12)
        matrix_layout.setSpacing(8)
        colors = version_matrix.CHIP_COLORS
        legend = QLabel(
            "版本标识："
            f"<span style='color:{colors[STATUS_SUCCESS]}'>● 加载成功</span>&nbsp;&nbsp;"
            f"<span style='color:{colors[STATUS_ERROR]}'>● 测试异常</span>&nbsp;&nbsp;"
            f"<span style='color:{colors[STATUS_FAILED]}'>● 加载失败</span>&nbsp;&nbsp;"
            f"<span style='color:{colors[STATUS_UNTESTED]}'>● 未检测</span>&nbsp;&nbsp;"
            f"<span style='color:{colors[version_matrix.MISSING]}'>● 未安装</span>")
        legend.setTextFormat(Qt.RichText)
        legend.setWordWrap(True)
        matrix_layout.addWidget(legend)
        matrix_layout.addWidget(muted(
            "单元格里显示的是 Blender 主次版本号（如 3.0 / 4.0 / 5.0），颜色代表该版本的真实检测结果。"
            "只有完成兼容性检测的版本才会变成绿 / 黄 / 红；未检测显示灰色，未安装显示深灰。"
            "点击单元格查看时间、错误摘要与完整日志。加载成功仅代表注册与启用完成，不代表全部功能正常。"))
        self.matrix = QTableWidget(0, 4)
        self.matrix.setHorizontalHeaderLabels(["选择 ▾", "插件", "插件版本", "类型"])
        setup_table(self.matrix, row_height=36)
        self.matrix.setItemDelegate(NoFocusDelegate(self.matrix))
        self.matrix.horizontalHeader().setToolTip("点击“选择”列标题可全选 / 全不选")
        self.matrix.horizontalHeader().sectionClicked.connect(self._header_clicked)
        self.matrix.cellClicked.connect(self._open_cell)
        matrix_layout.addWidget(self.matrix, 1)
        self.tabs.addTab(matrix_page, "插件目录")

        records_page = QWidget()
        records_layout = QVBoxLayout(records_page)
        records_layout.setContentsMargins(12, 10, 12, 12)
        records_layout.setSpacing(8)
        filters = QHBoxLayout()
        self.record_version = QComboBox()
        self.record_version.addItem("全部 Blender 版本", "")
        self.record_version.currentIndexChanged.connect(self.fill_records)
        self.record_status = QComboBox()
        for label, key in [("全部结果", ""), ("加载成功", STATUS_SUCCESS), ("加载失败", STATUS_FAILED),
                           ("测试异常", STATUS_ERROR), ("未测试", STATUS_UNTESTED)]:
            self.record_status.addItem(label, key)
        self.record_status.currentIndexChanged.connect(self.fill_records)
        self.record_search = QLineEdit()
        self.record_search.setPlaceholderText("搜索插件名称 / 模块")
        self.record_search.textChanged.connect(self.fill_records)
        filters.addWidget(self.record_version)
        filters.addWidget(self.record_status)
        filters.addWidget(self.record_search, 1)
        records_layout.addLayout(filters)
        self.records = QTableWidget(0, 8)
        self.records.setHorizontalHeaderLabels(
            ["时间", "插件", "Blender 版本", "类型", "结果", "耗时", "退出码", "说明"])
        setup_table(self.records)
        self.records.cellDoubleClicked.connect(self._open_record)
        records_layout.addWidget(self.records, 1)
        self.record_hint = muted("双击记录查看完整日志。")
        records_layout.addWidget(self.record_hint)
        self.tabs.addTab(records_page, "测试记录")

        self.ctx.addonsChanged.connect(self.fill_matrix)
        self.ctx.testsChanged.connect(self._refresh_all)
        self.ctx.versionsChanged.connect(self._refresh_all)

    def on_show(self) -> None:
        self._refresh_all()

    def _refresh_all(self) -> None:
        self._sync_version_filter()
        self.fill_matrix()
        self.fill_records()

    def _sync_version_filter(self) -> None:
        current = self.record_version.currentData()
        self.record_version.blockSignals(True)
        self.record_version.clear()
        self.record_version.addItem("全部 Blender 版本", "")
        for version in self.ctx.versions():
            self.record_version.addItem(f"Blender {version.version}", version.version)
        index = self.record_version.findData(current) if current else 0
        self.record_version.setCurrentIndex(max(0, index))
        self.record_version.blockSignals(False)

    # ---------- 矩阵 ----------
    def fill_matrix(self) -> None:
        checked = {self._row_module(row) for row in range(self.matrix.rowCount())
                   if self._is_checked(row)}
        version = self.ctx.current_version()
        versions = self.ctx.versions()
        # 优先用已扫描缓存，避免每次切页都重新扫描插件目录
        addons = self.ctx.cached_addons(version) if version else None
        if addons is None:
            addons = self.ctx.addons(version) if version else []
        key = self.ctx.matrix_key(addons)
        # 数据没变化时直接跳过整表重建，重复切页不再有延迟
        if key == self._fill_key and self.matrix.rowCount() == len(addons):
            return
        self._matrix_addons = addons
        self._matrix_cells = []
        self.matrix.setRowCount(0)
        self.matrix.setColumnCount(4 + len(versions))
        headers = (["选择 ▾", "插件", "插件版本", "类型"]
                   + [f"Blender {v.short_version}" for v in versions])
        self.matrix.setHorizontalHeaderLabels(headers)
        for offset, target in enumerate(versions):
            header_item = self.matrix.horizontalHeaderItem(4 + offset)
            if header_item is not None:
                header_item.setToolTip(f"Blender {target.version}\n{target.exe}")
            self.matrix.setColumnWidth(4 + offset, 110)
        self.matrix.setRowCount(len(addons))
        matrix = self.ctx.cached_matrix(key)

        for row, addon in enumerate(addons):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            check.setCheckState(Qt.Checked if addon.module in checked else Qt.Unchecked)
            check.setData(Qt.UserRole, addon.module)
            self.matrix.setItem(row, 0, check)
            self.matrix.setItem(row, 1, make_item(addon.name, tooltip=f"{addon.name}\n{addon.module}"))
            self.matrix.setItem(row, 2, make_item(addon.version))
            self.matrix.setItem(row, 3, make_item(addon.type_label))
            cells = matrix.get(addon.module, []) if matrix else []
            self._matrix_cells.append(cells)
            for offset in range(len(versions)):
                if offset < len(cells):
                    cell = cells[offset]
                    # 未安装的版本不显示版本号，只留占位，避免把“未安装”误当成“未检测”
                    item = status_item(cell.chip_text if cell.installed else "—", cell.color)
                    item.setToolTip(cell.tooltip())
                    item.setData(Qt.UserRole, cell.test.id if cell.test else "")
                else:
                    # 没有缓存时先放占位，真实结果由后台线程算完再回填
                    item = status_item("…", "#7c8ba1")
                    item.setToolTip("正在计算该插件在已登记版本中的安装与检测结果…")
                item.setTextAlignment(Qt.AlignCenter)
                self.matrix.setItem(row, 4 + offset, item)
        if not addons:
            self.record_hint.setText("当前版本没有插件，或尚未选择 Blender 版本。")
        self._fill_key = key

        if matrix or not addons:
            self._matrix_pending = None
        else:
            self._matrix_pending = (key, list(addons))
            self._matrix_timer.start(120)

    def _apply_matrix_cells(self, matrix: dict) -> None:
        """只回填版本结果列，表格结构与勾选状态保持不变。"""
        if not matrix:
            return
        for row, addon in enumerate(self._matrix_addons):
            if row >= self.matrix.rowCount():
                break
            cells = matrix.get(addon.module, [])
            if row < len(self._matrix_cells):
                self._matrix_cells[row] = cells
            for offset, cell in enumerate(cells):
                column = 4 + offset
                if column >= self.matrix.columnCount():
                    break
                item = self.matrix.item(row, column)
                if item is None:
                    item = status_item("", cell.color)
                    item.setTextAlignment(Qt.AlignCenter)
                    self.matrix.setItem(row, column, item)
                # 未安装的版本不显示版本号，只留占位，避免把“未安装”误当成“未检测”
                item.setText(cell.chip_text if cell.installed else "—")
                item.setForeground(QColor(cell.color))
                item.setToolTip(cell.tooltip())
                item.setData(Qt.UserRole, cell.test.id if cell.test else "")

    def _start_matrix_job(self) -> None:
        if not self._matrix_pending:
            return
        if self._matrix_worker and self._matrix_worker.isRunning():
            return
        key, addons = self._matrix_pending
        self._matrix_pending = None
        self._matrix_worker = FunctionWorker(self.ctx.multi_version_matrix, addons)
        self._matrix_worker.done.connect(lambda matrix, k=key: self._matrix_ready(k, matrix))
        self._matrix_worker.failed.connect(self._matrix_failed)
        self._matrix_worker.start()

    def _matrix_ready(self, key: tuple, matrix: dict) -> None:
        self.ctx.store_matrix(key, matrix)
        if key == self._fill_key:
            self._apply_matrix_cells(matrix)
        if self._matrix_pending:
            self._matrix_timer.start(10)

    def _matrix_failed(self, message: str = "", _trace: str = "") -> None:
        self.ctx.statusMessage.emit(f"多版本检测计算失败：{message}")
        if self._matrix_pending:
            self._matrix_timer.start(50)

    def wait_background(self, timeout_ms: int = 6000) -> bool:
        """退出前等待矩阵计算结束，避免后台线程被强制销毁。"""
        worker = self._matrix_worker
        if worker and worker.isRunning():
            return worker.wait(timeout_ms)
        return True

    def _row_module(self, row: int) -> str:
        item = self.matrix.item(row, 0)
        return str(item.data(Qt.UserRole) or "") if item else ""

    def _is_checked(self, row: int) -> bool:
        item = self.matrix.item(row, 0)
        return bool(item and item.checkState() == Qt.Checked)

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.Checked if checked else Qt.Unchecked
        for row in range(self.matrix.rowCount()):
            item = self.matrix.item(row, 0)
            if item is not None:
                item.setCheckState(state)

    def _header_clicked(self, section: int) -> None:
        if section != 0:
            return
        menu = QMenu(self)
        menu.addAction("全选", lambda: self._set_all_checked(True))
        menu.addAction("全不选", lambda: self._set_all_checked(False))
        menu.exec(QCursor.pos())

    def _selected_rows(self) -> list[int]:
        return [row for row in range(self.matrix.rowCount()) if self._is_checked(row)]

    def _selected_addons(self) -> list:
        return [self._matrix_addons[r] for r in self._selected_rows() if r < len(self._matrix_addons)]

    def _open_cell(self, row: int, column: int) -> None:
        if column < 4 or row >= len(self._matrix_addons):
            return
        offset = column - 4
        if row >= len(self._matrix_cells) or offset >= len(self._matrix_cells[row]):
            return
        cell = self._matrix_cells[row][offset]
        if cell.test is not None:
            self.window.show_test_detail(cell.test)
        elif not cell.installed:
            self.ctx.statusMessage.emit(
                f"Blender {cell.version.version} 中没有安装 {self._matrix_addons[row].name}")
        else:
            self.ctx.statusMessage.emit(
                f"{self._matrix_addons[row].name} 尚未在 Blender {cell.version.version} 中检测")

    # ---------- 测试 ----------
    def test_selected_addons(self, all_versions: bool) -> None:
        current = self.ctx.current_version()
        if not current:
            return
        addons = self._selected_addons()
        if not addons:
            QMessageBox.information(self, "未选择插件", "请先勾选插件前方的选择框。")
            return
        if all_versions:
            self._run_all_versions(addons)
        else:
            self.window.run_tests([(current, a) for a in addons], "选中插件测试")

    def _run_all_versions(self, addons: list) -> None:
        """把插件与“实际安装了它的版本”组合成测试任务，未安装的版本直接跳过。"""
        tasks = []
        missing = []
        for version in self.ctx.versions():
            version_addons = self.ctx.addons(version)
            by_module = {a.module: a for a in version_addons}
            by_package = {version_matrix.package_name(a.module): a for a in version_addons}
            for addon in addons:
                target = (by_module.get(addon.module)
                          or by_package.get(version_matrix.package_name(addon.module)))
                if target:
                    tasks.append((version, target))
                else:
                    missing.append(f"{addon.name} @ Blender {version.version}")
        if not tasks:
            QMessageBox.information(self, "无法测试", "选中的插件没有安装在任何已登记版本中。")
            return
        self.window.run_tests(tasks, "全版本检测")
        if missing:
            self.ctx.statusMessage.emit(
                "已跳过未安装的版本：" + "；".join(missing[:5])
                + ("…" if len(missing) > 5 else ""))

    def retest_failed(self) -> None:
        version = self.ctx.current_version()
        if not version:
            return
        targets = []
        for addon in self.ctx.addons(version):
            test = self.ctx.store.latest_test(addon.module, version.version)
            if test and test.status in (STATUS_FAILED, STATUS_ERROR):
                targets.append(addon)
        if not targets:
            QMessageBox.information(self, "无需重测", "当前版本没有失败或异常的测试记录。")
            return
        self.window.run_tests([(version, a) for a in targets], "重测失败项")

    # ---------- 记录 ----------
    def fill_records(self) -> None:
        version_filter = self.record_version.currentData() or ""
        status_filter = self.record_status.currentData() or ""
        query = self.record_search.text().strip().lower()
        records = []
        for test in self.ctx.store.tests:
            if version_filter and test.blender_version != version_filter:
                continue
            if status_filter and test.status != status_filter:
                continue
            if query and query not in f"{test.addon_name} {test.module}".lower():
                continue
            records.append(test)
        records.sort(key=lambda t: t.tested_at, reverse=True)
        key = (version_filter, status_filter, query, len(records),
               records[0].tested_at if records else 0, self.ctx.store.test_revision)
        if key == self._records_key:
            return
        self._records_key = key
        self._records = records
        self.records.setRowCount(len(records))
        for row, test in enumerate(records):
            self.records.setItem(row, 0, make_item(format_time(test.tested_at)))
            self.records.setItem(row, 1, make_item(test.addon_name, tooltip=test.module))
            self.records.setItem(row, 2, make_item(test.blender_version))
            self.records.setItem(row, 3, make_item(test.kind))
            label = STATUS_LABELS.get(test.status, test.status)
            if test.stale:
                label += "（可能失效）"
            self.records.setItem(row, 4, status_item(label, STATUS_COLORS.get(test.status, "#7c8ba1")))
            self.records.setItem(row, 5, make_item(f"{test.duration_ms / 1000:.1f}s" if test.duration_ms else "—"))
            self.records.setItem(row, 6, make_item(str(test.exit_code if test.exit_code is not None else "—")))
            self.records.setItem(row, 7, make_item(test.message[:100], tooltip=test.message))
        self.record_hint.setText(f"共 {len(records)} 条记录。双击记录查看完整日志；"
                                 f"日志目录：{self.ctx.store.settings.get('log_dir', '')}")

    def _open_record(self, row: int, _column: int) -> None:
        records = getattr(self, "_records", [])
        if row < len(records):
            self.window.show_test_detail(records[row])

    def refresh(self) -> None:
        version = self.ctx.current_version()
        if version:
            self.ctx.invalidate_addons(version.exe)
            self.ctx.invalidate_enabled(version.exe)
        self._fill_key = None
        self._records_key = None
        self.ctx.addonsChanged.emit()
        self._refresh_all()
