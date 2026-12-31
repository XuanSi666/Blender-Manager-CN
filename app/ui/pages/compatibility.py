"""兼容性测试页：多版本矩阵、批量测试与历史记录。"""
from __future__ import annotations

from threading import Event
from time import perf_counter

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QCursor
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu,
                               QPushButton, QProgressBar, QTableWidget, QTableWidgetItem,
                               QTabWidget, QVBoxLayout, QWidget)

from app.context import AppContext
from app.ui.message_box import QMessageBox
from app.services.diagnostics import log, error
from app.ui.runtime_log import show_log
from app.core import addon_scan, compact_check, version_matrix
from app.models import (STATUS_COLORS, STATUS_ERROR, STATUS_FAILED,
                        STATUS_SUCCESS, STATUS_UNTESTED, format_time)
from app.ui.pages import BasePage
from app.ui.widgets import (QComboBox, NoFocusDelegate, PluginTable, SectionTitle, make_item, muted, setup_table,
                            status_item)
from app.workers.tasks import FunctionWorker, ProgressWorker


@addon_scan.shared_scan()
def _scan_catalog(versions, extra_dirs, report):
    result = []
    for i, version in enumerate(versions):
        report(i, len(versions), version.version)
        result.append((version, addon_scan.scan_version(version, extra_dirs)))
    return result


@addon_scan.shared_scan()
def _collect_tasks(versions, addons, extra_dirs, stopped, progress):
    tasks = []
    missing = 0
    for i, version in enumerate(versions):
        if stopped.is_set():
            break
        progress(i, len(versions), f"Blender {version.version}")
        log("扫描插件目录", 版本=version.version, 序号=i + 1, 总数=len(versions))
        items = addon_scan.scan_version(version, extra_dirs)
        log("扫描完成", 版本=version.version, 数量=len(items))
        by_module = {a.module: a for a in items}
        for addon in addons:
            target = by_module.get(addon.module)
            if target:
                tasks.append((version, target))
            else:
                missing += 1
        progress(i + 1, len(versions), f"Blender {version.version}")
    return tasks, missing


def _prepare(versions, addons, extra_dirs, stopped, report, history, cache, all_versions=True):
    if all_versions:
        def scan_progress(done, total, label):
            report(done, total, "扫描插件目录 · " + label)
        tasks, missing = _collect_tasks(versions, addons, extra_dirs, stopped, scan_progress)
    else:
        tasks, missing = [(versions[0], addon) for addon in addons], 0
    if stopped.is_set() or not tasks:
        return tasks, missing, 0, None
    if cache is not None:
        return tasks, missing, 0, compact_check.preview(tasks, cache, stopped, report)
    pending = compact_check.incremental(tasks, history, stopped, report)
    return pending, missing, len(tasks) - len(pending), None


class CompatibilityPage(BasePage):
    def __init__(self, ctx: AppContext, window):
        super().__init__(ctx, window)
        self._catalog = {}
        self._catalog_worker = None
        self._catalog_stamp = None
        self._catalog_rows = []
        self._matrix_addons = []
        self._matrix_cells = []
        self._fill_key = None
        self._records_key = None
        self._matrix_pending = None
        self._paint_job = None
        self._detail_payload = None
        self._paint_timer = QTimer(self)
        self._paint_timer.setSingleShot(True)
        self._paint_timer.timeout.connect(self._paint_rows)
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
        header.addWidget(QLabel("检测方式"))
        self.mode = QComboBox()
        self.mode.addItem("快速 API 预检", "api")
        self.mode.addItem("Blender 后台实测", "blender")
        self.mode.setAccessibleName("检测方式")
        header.addWidget(self.mode)
        self.test_selected = QPushButton("检测当前版本")
        self.test_selected.setToolTip("检查当前版本已安装或共享目录中可用的勾选插件")
        self.test_selected.clicked.connect(lambda: self.test_selected_addons(all_versions=False))
        self.test_every = QPushButton("检测全部版本")
        self.test_every.setObjectName("ghost")
        self.test_every.setToolTip("逐版本优先使用本地安装，其次使用共享目录，跳过无可用文件的组合")
        self.test_every.clicked.connect(lambda: self.test_selected_addons(all_versions=True))
        self.retest = QPushButton("重测失败/异常")
        self.retest.setObjectName("ghost")
        self.retest.clicked.connect(self.retest_failed)
        self.retest.setToolTip("按所选方式检查当前版本上次后台实测失败、异常或有收尾警告的插件")
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setObjectName("ghost")
        self.refresh_button.clicked.connect(self.refresh)
        for button in (self.test_selected, self.test_every, self.retest, self.refresh_button):
            header.addWidget(button)
        layout.addLayout(header)
        self.mode_hint = muted("")
        layout.addWidget(self.mode_hint)
        self._reused = 0
        self._scan_job = None
        self._scan_token = None
        self._stop_scan = Event()
        self._skipped = 0
        line = QHBoxLayout()
        self.batch_label = QLabel()
        self.batch_label.setTextFormat(Qt.PlainText)
        self.batch_label.setWordWrap(True)
        self.batch_bar = QProgressBar()
        self.batch_bar.setFixedWidth(160)
        self.stop_button = QPushButton("取消检测")
        self.stop_button.clicked.connect(self._cancel)
        for widget in (self.batch_label, self.batch_bar, self.stop_button):
            widget.hide()
            line.addWidget(widget, 1 if widget is self.batch_label else 0)
        layout.addLayout(line)

        self.tabs = QTabWidget()
        self.runtime_button = QPushButton("运行日志")
        self.runtime_button.setObjectName("ghost")
        self.runtime_button.setToolTip("查看本次和上次运行日志、界面超时调用栈")
        self.runtime_button.clicked.connect(lambda: show_log(self))
        self.detail_button = QPushButton("检测详情")
        self.detail_button.setObjectName("ghost")
        self.detail_button.setEnabled(False)
        self.detail_button.clicked.connect(self.show_detection_detail)
        corner = QWidget()
        corner_layout = QHBoxLayout(corner)
        corner_layout.setContentsMargins(0, 0, 0, 0)
        corner_layout.setSpacing(6)
        corner_layout.addWidget(self.detail_button)
        corner_layout.addWidget(self.runtime_button)
        self.tabs.setCornerWidget(corner)
        layout.addWidget(self.tabs, 1)

        matrix_page = QWidget()
        matrix_layout = QVBoxLayout(matrix_page)
        matrix_layout.setContentsMargins(12, 10, 12, 12)
        matrix_layout.setSpacing(8)
        legend = self.legend = QLabel()
        legend.setTextFormat(Qt.RichText)
        legend.setWordWrap(True)
        options = QHBoxLayout()
        options.addWidget(legend, 1)
        self.reuse = QCheckBox("全版本跳过已通过项")
        self.reuse.setChecked(True)
        self.reuse.setToolTip("仅跳过文件和版本标识未变化、上次正常退出的成功项。外部依赖变更后请取消勾选重测。")
        options.addWidget(self.reuse)
        matrix_layout.addLayout(options)
        self.catalog_hint = muted("")
        matrix_layout.addWidget(self.catalog_hint)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.matrix = PluginTable(0, 4)
        self.matrix.setHorizontalHeaderLabels(["选择", "插件", "插件版本", "类型"])
        setup_table(self.matrix, stretch_last=False, row_height=36)
        # 自动测量每列会在改一个单元格时反复扫描整表。只在结构变化时测量一次。
        self.matrix.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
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
        self.records.setItemDelegate(NoFocusDelegate(self.records))
        self.records.cellDoubleClicked.connect(self._open_record)
        records_layout.addWidget(self.records, 1)
        self.record_hint = muted("双击记录查看完整日志。")
        records_layout.addWidget(self.record_hint)
        self.tabs.addTab(records_page, "测试记录")

        self.ctx.addonsChanged.connect(self.fill_matrix)
        self.ctx.testsChanged.connect(self._tests_changed)
        self.ctx.versionsChanged.connect(self._refresh_all)
        self._mode_changed()

    def on_show(self) -> None:
        self._refresh_all()

    def showEvent(self, event):
        super().showEvent(event)
        self.fill_matrix()

    def _tests_changed(self):
        log("刷新检测页", 行数=self.matrix.rowCount())
        self.fill_matrix()
        log("更新测试记录", 记录数=len(self.ctx.store.data.get("tests", [])))
        self.fill_records()
        log("检测页同步刷新完成")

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
    def _catalog_progress(self, i, total, label):
        self.catalog_hint.setText(f"正在汇总插件目录 {i+1}/{total} · Blender {label}")

    def _catalog_ready(self, result):
        if self.sender().epoch != self.ctx._epoch:
            return
        for version, items in result:
            if self.ctx.cached_addons(version) is None:
                self.ctx.set_cached_addons(version, items)

    def _catalog_failed(self, message, trace):
        self.sender().failed_scan = True
        self.catalog_hint.setText("汇总插件目录失败，请刷新重试。" + message)

    def _catalog_finished(self):
        worker, self._catalog_worker = self._catalog_worker, None
        if not worker.failed_scan or worker.epoch != self.ctx._epoch:
            self.fill_matrix()
        worker.deleteLater()

    def _sources(self, versions, current):
        # 所有版本串行扫描，共用目录只解析一次。已缓存的当前版本可以先显示。
        cached = {v.exe.lower(): self.ctx.cached_addons(v) for v in versions}
        missing = [v for v in versions if cached[v.exe.lower()] is None]
        if missing and not self._catalog_worker and self.isVisible():
            extra = self.ctx.extra_dirs()
            job = self._catalog_worker = ProgressWorker(
                lambda report: _scan_catalog(missing, extra, report))
            job.epoch = self.ctx._epoch
            job.failed_scan = False
            job.progress.connect(self._catalog_progress)
            job.done.connect(self._catalog_ready)
            job.failed.connect(self._catalog_failed)
            job.finished.connect(self._catalog_finished)
            job.start()
        stamp = (current.exe if current else "", self.ctx._epoch,
                 tuple((k, id(v)) for k, v in cached.items()))
        if stamp != self._catalog_stamp:
            self._catalog_stamp = stamp
            self._catalog = {k: {a.module: a for a in items or ()} for k, items in cached.items()}
            # 同一模块只占一行。名称与版本优先展示当前安装，其次其他安装，最后共享目录。
            rows = {}
            for v in sorted(versions, key=lambda v: v != current):
                for a in self._catalog[v.exe.lower()].values():
                    existing = rows.get(a.module)
                    if existing is None or (existing.extra.get("shared_only") and not a.extra.get("shared_only")):
                        rows[a.module] = a
            self._catalog_rows = sorted(rows.values(), key=lambda a: (a.name.casefold(), a.module))
        if not missing:
            self.catalog_hint.setText(
                f"共 {len(self._catalog_rows)} 个插件 · 各版本已安装及共享目录。优先检测本版本副本，点击版本号查看详情。")
        return self._catalog_rows

    def fill_matrix(self) -> None:
        checked = {self._row_module(row) for row in range(self.matrix.rowCount())
                   if self._is_checked(row)}
        version = self.ctx.current_version()
        versions = self.ctx.versions()
        addons = self._sources(versions, version)
        key = ("catalog", self._catalog_stamp, tuple((v.exe, v.version) for v in versions),
               (self.mode.currentData(), self.ctx.store.test_revision))
        # 数据没变化时直接跳过整表重建，重复切页不再有延迟
        if key == self._fill_key and self.matrix.rowCount() == len(addons):
            return
        self._paint_timer.stop()
        self._paint_job = None
        # 仅测试记录变化时保持现有行、勾选与滚动位置，后台只更新结果列。
        if (self._fill_key and key[:-1] == self._fill_key[:-1] and addons
                and self.matrix.rowCount() == len(addons)
                and [a.module for a in addons] == [a.module for a in self._matrix_addons]):
            self._fill_key = key
            self._matrix_addons = addons
            self._matrix_pending = (key, list(addons))
            self._matrix_timer.start(0)
            return
        self._matrix_addons = addons
        self._matrix_cells = []
        self.matrix.setRowCount(0)
        self.matrix.setColumnCount(4 + len(versions))
        headers = (["选择", "插件", "插件版本", "类型"]
                   + [f"Blender {v.short_version}" for v in versions])
        self.matrix.setHorizontalHeaderLabels(headers)
        for offset, target in enumerate(versions):
            header_item = self.matrix.horizontalHeaderItem(4 + offset)
            if header_item is not None:
                header_item.setToolTip(f"Blender {target.version}\n{target.exe}")
            width = self.matrix.horizontalHeader().fontMetrics().horizontalAdvance(headers[4 + offset])
            self.matrix.setColumnWidth(4 + offset, max(90, width + 24))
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
                    item = status_item(cell.matrix_text, cell.color)
                    item.setToolTip(cell.tooltip())
                    item.setData(Qt.UserRole, cell.test.id if cell.test else "")
                else:
                    # 没有缓存时先放占位，真实结果由后台线程算完再回填
                    item = status_item("…", "#7c8ba1")
                    item.setToolTip("正在计算该插件在已登记版本中的安装与检测结果…")
                item.setTextAlignment(Qt.AlignCenter)
                self.matrix.setItem(row, 4 + offset, item)
        self.matrix.sync_checked_rows()
        for column in range(4):
            self.matrix.resizeColumnToContents(column)
        self.matrix.setColumnWidth(1, min(self.matrix.columnWidth(1), 260))

        self._fill_key = key

        if matrix or not addons:
            self._matrix_pending = None
        else:
            self._matrix_pending = (key, list(addons))
            self._matrix_timer.start(120)

    def _paint_rows(self) -> None:
        """限时分批回填，给进度、取消和窗口重绘留出事件处理时间。"""
        if not self._paint_job:
            return
        key, matrix, row, started = self._paint_job
        self._paint_job = None
        if key != self._fill_key:
            return
        stop = min(len(self._matrix_addons), self.matrix.rowCount())
        deadline = perf_counter() + 0.008
        while row < stop:
            cells = matrix.get(self._matrix_addons[row].module, [])
            if self._matrix_cells[row] != cells:
                for offset, cell in enumerate(cells):
                    column = 4 + offset
                    if column >= self.matrix.columnCount():
                        break
                    item = self.matrix.item(row, column)
                    item.setText(cell.matrix_text)
                    item.setForeground(QColor(cell.color))
                    item.setToolTip(cell.tooltip())
                    item.setData(Qt.UserRole, cell.test.id if cell.test else "")
                self._matrix_cells[row] = cells
            row += 1
            if row < stop and perf_counter() >= deadline:
                self._paint_job = (key, matrix, row, started)
                self._paint_timer.start(1)
                return
        log("兼容矩阵回填完成", 行数=row, 耗时毫秒=round((perf_counter()-started)*1000))

    def _start_matrix_job(self) -> None:
        if not self._matrix_pending:
            return
        if self._matrix_worker is not None:
            return
        key, addons = self._matrix_pending
        self._matrix_pending = None
        log("兼容矩阵计算开始", 行数=len(addons), 修订=key[-1])
        self._matrix_worker = FunctionWorker(
            version_matrix.catalog_matrix, addons, self.ctx.versions(), self._catalog,
            self.ctx.store, self.mode.currentData())
        self._matrix_worker.matrix_key = key
        self._matrix_worker.done.connect(self._matrix_received, Qt.QueuedConnection)
        self._matrix_worker.failed.connect(self._matrix_failed)
        self._matrix_worker.finished.connect(self._matrix_finished, Qt.QueuedConnection)
        self._matrix_worker.start()

    def _matrix_finished(self):
        self._matrix_worker = None
        if self._matrix_pending:
            self._matrix_timer.start(10)

    def _matrix_received(self, matrix):
        self._matrix_ready(self.sender().matrix_key, matrix)

    def _matrix_ready(self, key: tuple, matrix: dict) -> None:
        log("兼容矩阵计算返回", 行数=len(matrix), 修订=key[-1])
        self.ctx.store_matrix(key, matrix)
        if key == self._fill_key:
            self._paint_job = (key, matrix, 0, perf_counter())
            self._paint_rows()
        if self._matrix_pending:
            self._matrix_timer.start(10)

    def _matrix_failed(self, message: str = "", _trace: str = "") -> None:
        error("兼容矩阵计算失败", _trace or message)
        self.ctx.statusMessage.emit(f"多版本检测计算失败：{message}")
        if self._matrix_pending:
            self._matrix_timer.start(50)

    def wait_background(self, timeout_ms: int = 6000) -> bool:
        """退出前等待矩阵计算结束，避免后台线程被强制销毁。"""
        for worker in (self._catalog_worker, self._matrix_worker):
            if worker and worker.isRunning() and not worker.wait(timeout_ms):
                return False
        return True

    def _row_module(self, row: int) -> str:
        item = self.matrix.item(row, 0)
        return str(item.data(Qt.UserRole) or "") if item else ""

    def _is_checked(self, row: int) -> bool:
        item = self.matrix.item(row, 0)
        return bool(item and item.checkState() == Qt.Checked)

    def _set_all_checked(self, checked: bool) -> None:
        self.matrix.check_all(checked)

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
        if cell.show_api and cell.installed:
            self.window.show_text_dialog("快速 API 预检", [("插件", self._matrix_addons[row].name),
                                         ("结果", cell.status_label)], cell.tooltip())
        elif cell.test is not None:
            self.window.show_test_detail(cell.test)
        elif not cell.installed:
            self.ctx.statusMessage.emit(
                f"Blender {cell.version.version} 中没有安装 {self._matrix_addons[row].name}")
        else:
            self.ctx.statusMessage.emit(
                f"{self._matrix_addons[row].name} 尚未在 Blender {cell.version.version} 中检测")

    # ---------- 测试 ----------
    def _mode_changed(self):
        quick = self.mode.currentData() == "api"
        self.detail_button.setEnabled(quick and self._detail_payload is not None)
        self.detail_button.setToolTip("查看本次运行中最近一次快速 API 预检的索引与问题详情" if quick else "后台实测详情请双击测试记录查看")
        self.reuse.setVisible(not quick)
        labels = version_matrix.API_LABELS if quick else version_matrix.CHIP_LABELS
        self.legend.setText(("API 预检　" if quick else "后台实测　") + "&nbsp;&nbsp;".join(
            f"<span style='color:{version_matrix.CHIP_COLORS[k]}'>● {labels[k]}</span>"
            for k in (STATUS_SUCCESS, STATUS_ERROR, STATUS_FAILED, STATUS_UNTESTED)) + "　— 无可用文件")
        if self._fill_key is not None:
            self.fill_matrix()
        self.mode_hint.setText(
            "只检查版本声明和 API 引用，不启用插件。首次或索引失效时会后台启动 Blender 建索引。颜色只表示预检结果，不能证明插件可加载。"
            if quick else
            "后台启动 Blender 并加载插件，结果更新到版本表和测试记录。会执行插件代码，请仅检测可信插件。")

    def test_selected_addons(self, all_versions: bool) -> None:
        current = self.ctx.current_version()
        if not current:
            return
        addons = self._selected_addons()
        if not addons:
            QMessageBox.information(self, "未选择插件", "请先勾选插件前方的选择框。")
            return
        skipped = 0
        if not all_versions:
            if self.ctx.cached_addons(current) is None:
                self.batch_label.setText("正在读取当前版本的插件目录，请稍后再试。")
                self.batch_label.show()
                return
            candidates = self._catalog.get(current.exe.lower(), {})
            selected = [candidates[a.module] for a in addons if a.module in candidates]
            skipped = len(addons) - len(selected)
            if not selected:
                self.batch_ended(f"Blender {current.version} 没有所选插件的可用文件。")
                return
            addons = selected
        self.run_selected(current, addons, all_versions, self.mode.currentData() == "api",
                          skipped=skipped)

    def run_selected(self, current, addons, all_versions, preview, retry=False, skipped=0):
        if self.preparing or (self.window.test_service and self.window.test_service.running):
            QMessageBox.information(self, "检测进行中", "请等待当前检测完成。")
            return
        self.mode.setCurrentIndex(self.mode.findData("api" if preview else "blender"))
        scope = "全版本" if all_versions else ("重测失败/异常" if retry else "当前版本")
        method = self.mode.currentText()
        self._scan_title = f"{method} · {scope}"
        self._skipped = skipped
        if not preview and not all_versions:
            if not self.window.run_tests([(current, a) for a in addons], self._scan_title):
                self.batch_ended(f"{self._scan_title} · 未启动检测。")
            return
        versions = self.ctx.versions() if all_versions else [current]
        extra_dirs = self.ctx.extra_dirs()
        stopped = self._stop_scan = Event()
        total = len(versions) if all_versions else len(addons)
        self._scan_token = self.window.begin_task(self._scan_title, total, timeout=1800)
        self.batch_progress(self._scan_title, 0, total, "准备中")
        cache = self.ctx.store.path.parent / "api" if preview else None
        history = self.ctx.store.tests if not preview and self.reuse.isChecked() else []
        self._scan_job = ProgressWorker(
            lambda report: _prepare(versions, addons, extra_dirs, stopped, report, history, cache, all_versions))
        self._scan_job.progress.connect(self._scan_progress)
        self._scan_job.done.connect(self._scan_ready)
        self._scan_job.failed.connect(self._scan_error)
        self._scan_job.start()

    @property
    def preparing(self):
        return self._scan_token is not None

    def batch_progress(self, title, done, total, label):
        self.batch_label.setText(f"{title} {done}/{total} · {label}")
        self.batch_bar.setRange(0, total)
        self.batch_bar.setValue(done)
        self.batch_label.show()
        self.batch_bar.show()
        self.stop_button.show()
        for button in (self.test_every, self.test_selected, self.retest, self.mode, self.reuse):
            button.setEnabled(False)

    def batch_ended(self, text):
        if self._skipped and text:
            text += f"  跳过 {self._skipped} 个无可用文件的组合。"
        if self._reused and text:
            text += f" 复用 {self._reused} 项历史结果。"
        self._skipped = self._reused = 0
        self.batch_label.setText(text)
        self.batch_label.setVisible(bool(text))
        self.batch_bar.hide()
        self.stop_button.hide()
        self.stop_button.setEnabled(True)
        for button in (self.test_every, self.test_selected, self.retest, self.mode, self.reuse):
            button.setEnabled(True)

    def _cancel(self):
        log("用户取消检测", 正在扫描=self.preparing)
        if self.preparing:
            self._stop_scan.set()
            self.stop_button.setEnabled(False)
            self.batch_label.setText(f"{self._scan_title} · 正在取消…")
        elif self.window.test_service:
            self.window.test_service.cancel()

    def _scan_progress(self, done, total, label):
        if not self._stop_scan.is_set():
            self.batch_progress(self._scan_title, done, total, label)
            self.window.update_task(self._scan_token, done, total, label)

    def _scan_error(self, message, _trace):
        text = f"{self._scan_title} · 准备失败：{message}"
        error(text, _trace or message)
        self.window.fail_task(self._scan_token, text)
        self._scan_token = None
        self.batch_ended(text)

    def _scan_ready(self, result):
        tasks, missing, reused, preview = result
        title = self._scan_title
        log("检测准备结束", 任务=title, 组合=len(tasks), 复用=reused, 跳过=missing, 取消=self._stop_scan.is_set())
        self.window.end_task(self._scan_token)
        self._scan_token = None
        if self._stop_scan.is_set():
            self.batch_ended(f"{title} · 已取消。")
            return
        missing += self._skipped
        self._skipped, self._reused = missing, reused
        if not tasks:
            reason = "没有需要重新检测的项目。" if reused else "在登记版本和共享目录中均未找到所选插件。"
            self.batch_ended(f"{title} · {reason}")
            return
        if preview is not None:
            summary, rows, results = preview
            ok = sum(x["status"] == STATUS_SUCCESS for x in results.values())
            red = sum(x["status"] == STATUS_FAILED for x in results.values())
            yellow = sum(x["status"] == STATUS_ERROR for x in results.values())
            text = f"共 {len(tasks)} 项，未发现明显问题 {ok}，待核实 {yellow}，版本或机制不符 {red}。"
            try:
                self.ctx.store.save_api_results(results)
            except Exception as exc:
                error("预检结果保存失败", str(exc))
                text += f" 保存失败，版本标识未更新：{exc}"
            else:
                self.ctx.testsChanged.emit()
            log("快速 API 预检完成", 正常=ok, 待核实=yellow, 声明不符=red)
            detail_rows = [("结果", text + f" 跳过 {missing} 项无可用文件的组合。"),
                           ("范围", "检查版本声明及直接引用的 bpy.types 和 bpy.ops。动态接口、条件分支和其他插件提供的命令需人工核实。"),
                           ("提示", "未启用被测插件。预检不能证明兼容，不会覆盖后台实测记录。")]
            self._detail_payload = (title, detail_rows,
                "\n".join(summary + [""] + (rows or ["未发现明显的接口或版本声明问题。"])))
            self.detail_button.setEnabled(True)
            self.batch_ended(f"{title} · {text}")
            return
        if not self.window.run_tests(tasks, title):
            self.batch_ended(f"{title} · 未启动检测。")

    def show_detection_detail(self) -> None:
        """按需打开最近一次检测详情，检测完成时不主动弹窗。"""
        if not self._detail_payload:
            return
        title, rows, long_text = self._detail_payload
        self.window.show_text_dialog(title, rows, long_text, "索引与问题详情")

    def retest_failed(self) -> None:
        version = self.ctx.current_version()
        if not version:
            return
        targets = []
        for addon in self.ctx.addons(version):
            test = self.ctx.store.latest_test(addon.module, version.version)
            if test and (test.cleanup_warning or test.status in (STATUS_FAILED, STATUS_ERROR)):
                targets.append(addon)
        if not targets:
            QMessageBox.information(self, "无需重测", "当前版本没有失败或异常的测试记录。")
            return
        self.run_selected(version, targets, False, self.mode.currentData() == "api", retry=True)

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
            label = test.status_label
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
        self.ctx.invalidate_addons()
        self.ctx.invalidate_enabled()
        self._records_key = None
        self._refresh_all()
