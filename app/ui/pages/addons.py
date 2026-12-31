"""本地插件管理页：搜索、分类、启用状态、批量启用/禁用/卸载、详情。"""
from __future__ import annotations

from app.core import workbench
from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMenu, QPushButton,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from app.context import AppContext, summarize_enabled
from app.core import (addon_scan, addon_state, addon_toggle, live_bridge, pinyin,
                      prefs_backup, prefs_state, version_matrix)
from app.models import AddonInfo, BlenderVersion, format_time
from app.ui.message_box import QMessageBox
from app.ui.pages import BasePage
from app.ui.widgets import (QComboBox, PluginTable, SectionTitle, adaptive_columns,
                            install_adaptive_columns, make_item, muted, open_path,
                            setup_table, status_item, version_chip)
from app.workers.tasks import FunctionWorker, ProgressWorker

STATE_FILTERS = ["全部状态", "已启用", "未启用", "状态未知"]
TYPE_FILTERS = ["全部类型", "传统插件", "扩展", "单文件插件"]
# 文字列：(列号, 最小宽度, 最大宽度, None)；0/6/8 为固定控件列，不参与分配
ADDON_COLUMNS = [
    (1, 136, 300, None),   # 插件名称
    (2, 56, 76, None),     # 版本
    (3, 88, 120, None),    # 类型
    (4, 72, 120, None),    # 分类
    (5, 82, 100, None),    # 启用状态
    (7, 150, 420, None),   # 安装目录
]


class AddonsPage(BasePage):
    def __init__(self, ctx: AppContext, window):
        super().__init__(ctx, window)
        self._addons: list[AddonInfo] = []
        self._filtered: list[AddonInfo] = []
        self._state = None
        self._worker: ProgressWorker | None = None
        self._scan_worker: FunctionWorker | None = None
        self._snapshot_worker: FunctionWorker | None = None
        self._task_token: int | None = None
        self._bridge_checked: set[str] = set()
        self._state_sig = None
        self._render_key = None
        self._matrix: dict = {}
        self._matrix_key_value = None
        self._matrix_pending = None
        self._matrix_worker: FunctionWorker | None = None
        self._matrix_timer = QTimer(self)
        self._matrix_timer.setSingleShot(True)
        self._matrix_timer.timeout.connect(self._start_matrix_job)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        header = QHBoxLayout()
        header.addWidget(SectionTitle("本地插件管理"))
        header.addStretch()
        self.refresh_button = QPushButton("重新扫描")
        self.refresh_button.clicked.connect(self.rescan)
        self.snapshot_button = QPushButton("保存插件状态")
        self.snapshot_button.setObjectName("ghost")
        self.snapshot_button.setToolTip("把当前插件安装/启用清单与偏好设置保存为本地设置快照")
        self.snapshot_button.clicked.connect(self.save_plugin_state)
        self.enable_button = QPushButton("批量启用")
        self.enable_button.clicked.connect(lambda: self.batch_toggle(True))
        self.disable_button = QPushButton("批量禁用")
        self.disable_button.setObjectName("ghost")
        self.disable_button.clicked.connect(lambda: self.batch_toggle(False))
        self.uninstall_button = QPushButton("批量卸载")
        self.uninstall_button.setObjectName("danger")
        self.uninstall_button.clicked.connect(self.batch_uninstall)
        header.addWidget(self.refresh_button)
        header.addWidget(self.snapshot_button)
        header.addWidget(self.enable_button)
        header.addWidget(self.disable_button)
        header.addWidget(self.uninstall_button)
        layout.addLayout(header)

        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("输入插件名称或拼音首字母查找，例如 d 可找到“动画宝箱”")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._render)
        self.state_filter = QComboBox()
        self.state_filter.addItems(STATE_FILTERS)
        self.state_filter.currentIndexChanged.connect(self._render)
        self.type_filter = QComboBox()
        self.type_filter.addItems(TYPE_FILTERS)
        self.type_filter.currentIndexChanged.connect(self._render)
        self.path_button = QPushButton("打开插件目录")
        self.path_button.setObjectName("ghost")
        self.path_button.clicked.connect(self.open_addon_dir)
        self.bridge_button = QPushButton("实时桥接")
        self.bridge_button.setObjectName("ghost")
        self.bridge_button.setToolTip("安装/检查实时状态桥接：Blender 运行时读取真实启用状态")
        self.bridge_button.clicked.connect(self.show_bridge_dialog)
        self.add_dir_button = QPushButton("添加共享目录")
        self.add_dir_button.setToolTip("用于多版本检测。共享目录中的插件不会自动安装到当前版本。")
        self.add_dir_button.setObjectName("ghost")
        self.add_dir_button.clicked.connect(self.add_extra_dir)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.state_filter)
        filters.addWidget(self.type_filter)
        filters.addWidget(self.add_dir_button)
        filters.addWidget(self.bridge_button)
        filters.addWidget(self.path_button)
        layout.addLayout(filters)

        # 字母查找栏：位于搜索框下方，点击字母只看该首字母的插件
        self.active_letter: str | None = None
        letter_bar = QHBoxLayout()
        letter_bar.setSpacing(3)
        self.all_letter_button = QPushButton("全部")
        self.all_letter_button.setObjectName("letterAll")
        self.all_letter_button.setCheckable(True)
        self.all_letter_button.setChecked(True)
        self.all_letter_button.setFixedHeight(22)
        self.all_letter_button.clicked.connect(self._clear_letter)
        letter_bar.addWidget(self.all_letter_button)
        self.letter_buttons: dict[str, QPushButton] = {}
        for letter in pinyin.LETTERS:
            button = QPushButton(letter)
            button.setObjectName("letter")
            button.setCheckable(True)
            button.setFixedSize(24, 22)
            button.clicked.connect(
                lambda _checked=False, value=letter, btn=button:
                self._letter_clicked(value, btn.isChecked()))
            self.letter_buttons[letter] = button
            letter_bar.addWidget(button)
        letter_bar.addStretch()
        layout.addLayout(letter_bar)
        layout.addWidget(muted("仅显示当前版本已安装的插件。中文名按拼音首字母归类，"
                               "例如“动画宝箱”的首字母是 D，就排在 D 栏。"))

        self.table = PluginTable(0, 9)
        self.table.setHorizontalHeaderLabels(
            ["选择 ▾", "插件名称", "版本", "类型", "分类", "启用状态", "多版本兼容检测", "安装目录", "操作"])
        setup_table(self.table, row_height=48)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setToolTip("点击“选择”列标题可全选 / 全不选")
        header.sectionClicked.connect(self._header_clicked)
        for index in (0, 2, 3, 4, 5, 6, 8):
            header.setSectionResizeMode(index, QHeaderView.Fixed)
        # 插件名称优先保证可读宽度；路径列固定窄列（完整路径在提示与详情里），
        # 窗口过窄时改为横向滚动，而不是把名称压成省略号。
        header.setSectionResizeMode(1, QHeaderView.Interactive)
        header.setSectionResizeMode(7, QHeaderView.Interactive)
        header.resizeSection(0, 58)
        header.resizeSection(2, 58)
        header.resizeSection(3, 78)
        header.resizeSection(4, 84)
        header.resizeSection(5, 82)
        header.resizeSection(6, 150)
        header.resizeSection(7, 76)
        header.resizeSection(8, 208)
        install_adaptive_columns(self.table, ADDON_COLUMNS)
        self.table.cellDoubleClicked.connect(self._open_detail)
        self.table.horizontalHeaderItem(6).setToolTip(
            "每个版本显示最近一次检测。绿色=预检未发现问题或加载成功，黄色=待核实或实测异常，红色=声明不符或加载失败，"
            "灰色=尚未检测。点击版本号查看检测方式和详情。")
        layout.addWidget(self.table, 1)

        self.summary = muted("")
        layout.addWidget(self.summary)

        self.ctx.addonsChanged.connect(self._reload)
        # 隐藏页在 on_show 时刷新，避免结算检测时查桥接和重建整表。
        self.ctx.testsChanged.connect(self._tests_changed)
        self.ctx.versionsChanged.connect(self._reload)

        self._prefs_stamp: tuple[float, int] | None = None
        self._blender_running = False
        self._state_timer = QTimer(self)
        # 2 秒一次：文件时间戳 + 进程状态 + 实时模块签名都参与比较，
        # 既能捕捉“Blender 里改完并保存”，也能捕捉“只改未保存”。
        self._state_timer.setInterval(2000)
        self._state_timer.timeout.connect(self._poll_state)
        self._state_timer.start()

        self.setAcceptDrops(False)

    def _fit_name_column(self) -> None:
        """按窗口宽度优先补足被截断的文字列，再平均分配剩余空间。"""
        adaptive_columns(self.table, ADDON_COLUMNS)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "table"):
            self._fit_name_column()

    def _tests_changed(self):
        if self.isVisible():
            self._reload()

    def on_show(self) -> None:
        self._reload()

    def wait_background(self, timeout_ms: int = 6000) -> bool:
        """退出前等待后台扫描/版本标识计算结束，避免线程被强制销毁。"""
        ok = True
        for name in ("_matrix_worker", "_scan_worker"):
            worker = getattr(self, name, None)
            if worker and worker.isRunning():
                if not worker.wait(timeout_ms):
                    ok = False
        return ok

    def _reload(self) -> None:
        version = self.ctx.current_version()
        self._refresh_prefs_stamp(version)
        self._blender_running = bool(version and live_bridge.is_running(version))
        if version:
            self._ensure_bridge(version)
        if not self.isVisible():
            return  # on_show 会在打开页面时刷新
        cached = self.ctx.cached_addons(version) if version else None
        if version and cached is None:
            self._start_scan(version, force=False)
            self._addons = []
            self._state = None
            self._render()
            return
        self._addons = addon_scan.installed_only(cached or [])
        self._state = self.ctx.enabled_state(version, self._addons) if version else None
        self._state_sig = self._signature(version)
        # 页面数据没有变化时不再重绘整张表，避免每次切页都卡几百毫秒
        if self._render_key_now() == self._render_key:
            return
        self._render()

    def _ensure_bridge(self, version: BlenderVersion) -> None:
        """首次切到某版本时自动装好桥接（只写 startup 脚本，不动插件与启用状态）。"""
        try:
            if not self.ctx.store.settings.get("auto_install_bridge", True):
                return
            if live_bridge.installed(version):
                return
            key = version.exe.lower()
            if key in self._bridge_checked:
                return
            self._bridge_checked.add(key)
            ok, message = live_bridge.install(version)
            if not ok:
                self.ctx.statusMessage.emit("实时桥接：" + message)
        except Exception as exc:
            self.ctx.statusMessage.emit(f"实时桥接安装失败：{exc}")

    def _refresh_prefs_stamp(self, version) -> None:
        if not version:
            self._prefs_stamp = None
            return
        path = prefs_state.prefs_file(version)
        if path is None:
            self._prefs_stamp = None
            return
        try:
            self._prefs_stamp = (path.stat().st_mtime, path.stat().st_size)
        except Exception:
            self._prefs_stamp = None

    def _signature(self, version):
        """用于判断“状态是否真的变了”，避免每次轮询都重绘整张表。"""
        live_sig = None
        if version and self._blender_running:
            reply = live_bridge.query(version)
            if reply.get("ok"):
                live_sig = ("live", reply.get("instance", {}).get("pid"),
                            frozenset(reply.get("modules") or set()))
            else:
                live_sig = ("failed", str(reply.get("error") or ""))
        return (self._prefs_stamp, self._blender_running, live_sig)

    def _render_key_now(self):
        version = self.ctx.current_version()
        return (
            version.exe.lower() if version else "",
            self._state_sig,
            tuple((a.module, a.version, a.path) for a in self._addons),
            self.search.text().strip().lower(),
            self.state_filter.currentText(),
            self.type_filter.currentText(),
            self.active_letter,
            self.ctx.matrix_key(self._addons),
        )

    def _matrix_key(self, items: list[AddonInfo]):
        # 按版本与检测记录修订号复用安装目录的标识。
        return self.ctx.matrix_key(items)

    def _start_matrix_job(self) -> None:
        if not self._matrix_pending:
            return
        if self._matrix_worker and self._matrix_worker.isRunning():
            return
        key, items = self._matrix_pending
        self._matrix_pending = None
        self._matrix_worker = FunctionWorker(self.ctx.multi_version_matrix, items)
        self._matrix_worker.done.connect(lambda matrix, k=key: self._matrix_done(k, matrix))
        self._matrix_worker.failed.connect(self._matrix_failed)
        self._matrix_worker.start()

    def _matrix_done(self, key, matrix: dict) -> None:
        # 写入共享缓存，切换到多版本检测页时可以直接复用
        self.ctx.store_matrix(key, matrix)
        if key == self._matrix_key_value:
            self._matrix = matrix
            self._populate_chips()
        if self._matrix_pending:
            self._matrix_timer.start(10)

    def _matrix_failed(self, _message: str = "", _trace: str = "") -> None:
        if self._matrix_pending:
            self._matrix_timer.start(50)

    def _populate_chips(self) -> None:
        """兼容矩阵算完后只更新版本标识列，不重绘筛选条件与其它列。"""
        matrix = self._matrix
        if not matrix:
            return
        table = self.table
        max_width = 0
        max_height = 0
        for row, addon in enumerate(self._filtered):
            if row >= table.rowCount():
                break
            chips = self._version_chips(matrix.get(addon.module, []))
            hint = chips.sizeHint()
            max_width = max(max_width, hint.width())
            max_height = max(max_height, hint.height())
            table.setCellWidget(row, 6, chips)
            table.setRowHeight(row, max(48, hint.height() + 16))
        table.horizontalHeader().resizeSection(6, max(150, max_width + 18))
        if self._filtered and max_height:
            table.verticalHeader().setDefaultSectionSize(max(48, max_height + 16))

    def _chip_placeholder(self) -> QLabel:
        label = muted("…")
        label.setAlignment(Qt.AlignCenter)
        return label

    def _poll_state(self) -> None:
        """自动同步：Blender 启动/关闭、内部改插件状态、保存偏好，都能自动反映。"""
        if not self.isVisible():
            return
        version = self.ctx.current_version()
        if not version:
            return
        path = prefs_state.prefs_file(version)
        try:
            self._prefs_stamp = (path.stat().st_mtime, path.stat().st_size) if path else None
        except Exception:
            self._prefs_stamp = None
        running = bool(live_bridge.is_running(version))
        changed = running != self._blender_running
        self._blender_running = running
        signature = self._signature(version)
        if signature != self._state_sig:
            changed = True
            self._state_sig = signature
        if changed:
            self.ctx.invalidate_enabled(version.exe)
            if self.isVisible():
                self._reload()

    def rescan(self) -> None:
        version = self.ctx.current_version()
        if not version:
            QMessageBox.information(self, "未选择版本", "请先在顶部选择或添加 Blender 版本。")
            return
        self.ctx.invalidate_enabled(version.exe)
        self.ctx.invalidate_addons(version.exe)

    # ---------- 保存插件状态 ----------
    def save_plugin_state(self) -> None:
        """把当前插件安装/启用清单和偏好设置保存为快照。"""
        version = self.ctx.current_version()
        if not version:
            QMessageBox.information(self, "未选择版本", "请先在顶部选择或添加 Blender 版本。")
            return
        if prefs_state.prefs_file(version) is None:
            QMessageBox.information(
                self, "无法保存",
                "该版本还没有生成 userpref.blend。\n\n"
                "请先启动一次 Blender，在“偏好设置”里保存偏好后再保存设置快照。")
            return
        if self._snapshot_worker and self._snapshot_worker.isRunning():
            QMessageBox.information(self, "请稍候", "上一次插件状态保存还没有完成。")
            return
        try:
            keep = int(self.ctx.store.settings.get("prefs_keep_count",
                                                   prefs_backup.DEFAULT_KEEP) or 0)
        except (TypeError, ValueError):
            keep = prefs_backup.DEFAULT_KEEP
        extra_dirs = list(self.ctx.extra_dirs())
        self.snapshot_button.setEnabled(False)
        self.ctx.statusMessage.emit("正在保存插件状态与偏好的设置快照…")
        self._snapshot_worker = FunctionWorker(self._snapshot_job, version, keep, extra_dirs)
        self._snapshot_worker.done.connect(self._snapshot_done)
        self._snapshot_worker.failed.connect(self._snapshot_failed)
        self._snapshot_worker.start()

    def _snapshot_job(self, version: BlenderVersion, keep: int, extra_dirs: list[str]):
        record = prefs_backup.create_snapshot(
            self.ctx.store, version, reason="手动保存（插件管理）", extra_dirs=extra_dirs)
        retention = prefs_backup.apply_retention(self.ctx.store, keep)
        return record, retention

    def _snapshot_done(self, result) -> None:
        self.snapshot_button.setEnabled(True)
        record, retention = result
        enabled_text = (record.get("enabled_count", 0)
                        if record.get("enabled_known", True) else "未知（偏好文件不可解析）")
        message = (f"已保存 Blender {self.ctx.current_version().version if self.ctx.current_version() else ''}"
                   f" 的插件状态设置快照。\n\n"
                   f"安装插件：{record.get('installed_count', 0)} 个\n"
                   f"启用插件：{enabled_text}\n"
                   f"设置快照文件：{record.get('archive_path', '')}")
        if retention.get("deleted"):
            message += f"\n已按保留策略清理旧设置快照 {retention['deleted']} 份。"
        risk_count = int(record.get("risk_count", 0) or 0)
        if risk_count:
            names = "、".join(str(x) for x in (record.get("risk_addons") or [])[:8])
            message += (f"\n\n注意：{risk_count} 个第三方插件位于 Blender 安装目录内，"
                        f"替换安装目录时会丢失，需要备份：\n{names}")
        online_count = int(record.get("online_count", 0) or 0)
        if online_count:
            names = "、".join(
                str(item.get("name", "")) for item in (record.get("online_items") or [])[:8])
            message += (f"\n\n另有 {online_count} 个官方在线扩展无需备份，"
                        f"恢复设置快照后可在 Blender 的“获取扩展”中搜索安装：\n{names}")
        QMessageBox.information(self, "已保存", message)
        self.ctx.statusMessage.emit("插件状态设置快照已保存")

    def _snapshot_failed(self, message: str, trace: str) -> None:
        self.snapshot_button.setEnabled(True)
        QMessageBox.critical(self, "保存失败", f"{message}\n\n{trace[-1000:]}")

    def _start_scan(self, version: BlenderVersion, force: bool) -> None:
        if self._scan_worker and self._scan_worker.isRunning():
            return
        self._set_busy(True)
        self._task_token = self.window.begin_task(
            f"正在扫描 Blender {version.version} 的插件目录", 0, timeout=900)
        self.ctx.statusMessage.emit("正在扫描当前版本的插件目录。")
        self._scan_worker = FunctionWorker(addon_scan.scan_version, version, self.ctx.extra_dirs())
        self._scan_worker.done.connect(lambda items, v=version: self._scan_done(v, items))
        self._scan_worker.failed.connect(self._scan_failed)
        self._scan_worker.start()

    def _scan_done(self, version: BlenderVersion, items: list[AddonInfo]) -> None:
        self._set_busy(False)
        installed = addon_scan.installed_only(items)
        self.window.end_task(self._task_token, message=f"当前版本已安装 {len(installed)} 个插件")
        self._task_token = None
        self.ctx.set_cached_addons(version, items)
        self.ctx.invalidate_enabled(version.exe)
        if version != self.ctx.current_version():
            self.ctx.addonsChanged.emit()
            return
        self._addons = installed
        self._state = self.ctx.enabled_state(version, installed)
        self._state_sig = self._signature(version)
        self._render()
        self.ctx.statusMessage.emit(f"当前版本已安装 {len(installed)} 个插件")
        self.ctx.addonsChanged.emit()

    def _scan_failed(self, message: str, trace: str) -> None:
        self._set_busy(False)
        self.window.fail_task(self._task_token, f"插件扫描失败：{message}")
        self._task_token = None
        QMessageBox.critical(self, "扫描失败", f"{message}\n\n{trace[-1200:]}")

    def add_extra_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择插件目录（scripts 或 addons）")
        if not path:
            return
        resolved = path
        p = Path(path)
        if p.name.lower() != "addons" and (p / "addons").is_dir():
            resolved = str(p / "addons")
        dirs = self.ctx.store.settings.get("extra_addon_dirs", [])
        if not isinstance(dirs, list):
            dirs = []
        if resolved not in dirs:
            dirs = [*dirs, resolved]
            self.ctx.store.update_settings({"extra_addon_dirs": dirs})
        self.ctx.invalidate_addons()
        self.ctx.statusMessage.emit("已添加共享目录，可在「多版本检测」中查看。")

    def _letter_clicked(self, letter: str, checked: bool) -> None:
        if checked:
            self.active_letter = letter
            self.all_letter_button.setChecked(False)
            for key, button in self.letter_buttons.items():
                if key != letter:
                    button.setChecked(False)
        else:
            self.active_letter = None
            self.all_letter_button.setChecked(True)
        self._render()

    def _clear_letter(self) -> None:
        self.active_letter = None
        for button in self.letter_buttons.values():
            button.setChecked(False)
        self.all_letter_button.setChecked(True)
        self._render()

    def _render(self) -> None:
        version = self.ctx.current_version()
        query = self.search.text().strip().lower()
        state_filter = self.state_filter.currentText()
        type_filter = self.type_filter.currentText()

        items: list[AddonInfo] = []
        for addon in self._addons:
            if self.active_letter and pinyin.initial_of(addon.name) != self.active_letter:
                continue
            if query:
                if len(query) == 1:
                    # 单字母只按“名称 / 拼音首字母”查找：
                    # 不查路径、模块和作者，否则路径里的 "blender" 会让 d 匹配出全部插件。
                    if query not in addon.name.lower() and query.upper() != pinyin.initial_of(addon.name):
                        continue
                else:
                    haystack = (f"{addon.name} {addon.module} {addon.author} "
                                f"{addon.category} {addon.path}").lower()
                    if query not in haystack:
                        continue
            if type_filter != "全部类型" and addon.type_label != type_filter:
                continue
            enabled = self._state.is_enabled(addon.module) if self._state else None
            if state_filter == "已启用" and enabled is not True:
                continue
            if state_filter == "未启用" and enabled is not False:
                continue
            if state_filter == "状态未知" and enabled is not None:
                continue
            items.append(addon)
        # 统一按名称首字母 + 拼音顺序排序，中英文混排也稳定
        items.sort(key=lambda addon: pinyin.sort_key(addon.name))
        checked = {a.module for i, a in enumerate(self._filtered)
                   if self.table.item(i, 0) and self.table.item(i, 0).checkState() == Qt.Checked}
        if self._render_key and version and self._render_key[0] != version.exe.lower():
            checked.clear()
        self._filtered = items

        available = {pinyin.initial_of(addon.name) for addon in self._addons}
        for letter, button in self.letter_buttons.items():
            button.setEnabled(letter in available or letter == self.active_letter)

        matrix_key = self._matrix_key(items)
        if matrix_key != self._matrix_key_value:
            self._matrix_key_value = matrix_key
            # 复用先前计算过的版本标识。
            self._matrix = self.ctx.cached_matrix(matrix_key) or {}
        matrix = self._matrix
        has_matrix = bool(matrix)

        table = self.table
        table.clearSelection()
        table.setRowCount(len(items))
        max_chip_width = 0
        max_chip_height = 0
        for row, addon in enumerate(items):
            check = QTableWidgetItem("")
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            check.setCheckState(Qt.Checked if addon.module in checked else Qt.Unchecked)
            table.setItem(row, 0, check)
            table.setItem(row, 1, make_item(addon.name, tooltip=f"{addon.name}\n模块：{addon.module}"))
            table.setItem(row, 2, make_item(addon.version))
            table.setItem(row, 3, make_item(addon.type_label))
            table.setItem(row, 4, make_item(addon.category))
            enabled = self._state.is_enabled(addon.module) if self._state else None
            item = status_item(self._enabled_text(addon),
                               addon_state.COLOR_LIVE_ON if enabled else addon_state.COLOR_LIVE_OFF)
            item.setTextAlignment(Qt.AlignCenter)
            item.setToolTip(self._state.tooltip(addon.module) if self._state else "无法确定启用状态")
            table.setItem(row, 5, item)
            if has_matrix:
                chips = self._version_chips(matrix.get(addon.module, []))
                hint = chips.sizeHint()
                max_chip_width = max(max_chip_width, hint.width())
                max_chip_height = max(max_chip_height, hint.height())
            else:
                chips = self._chip_placeholder()
                hint = chips.sizeHint()
            table.setCellWidget(row, 6, chips)
            table.setRowHeight(row, max(48, hint.height() + 16))
            path_item = make_item(addon.path, tooltip=addon.path)
            table.setItem(row, 7, path_item)
            table.setCellWidget(row, 8, self._actions(addon, enabled))

        table.sync_checked_rows()
        # 列宽按真实标识尺寸自适应，保证管理器里的标识与预览大小完全一致
        if has_matrix:
            table.horizontalHeader().resizeSection(6, max(150, max_chip_width + 18))
        else:
            table.horizontalHeader().resizeSection(6, 150)
        adaptive_columns(self.table, ADDON_COLUMNS, remeasure=True)
        if items and max_chip_height:
            table.verticalHeader().setDefaultSectionSize(max(48, max_chip_height + 16))
        if items and not has_matrix:
            self._matrix_pending = (matrix_key, list(items))
            self._matrix_timer.start(120)
        else:
            self._matrix_pending = None
        self._render_key = self._render_key_now()

        enabled_count = disabled_count = unknown_count = 0
        if self._state:
            enabled_count, disabled_count, unknown_count = summarize_enabled(self._addons, self._state)
        version_text = f"Blender {version.version}" if version else "未选择版本"
        self.summary.setText(
            f"{version_text} · 共 {len(self._addons)} 个插件 · 已启用 {enabled_count} · 未启用 {disabled_count}"
            f" · 状态未知 {unknown_count} · 当前筛选显示 {len(items)} 个")
        if self._state:
            self.summary.setText(self.summary.text() + "  |  " + self._source_text())
            self.summary.setToolTip(self._source_tooltip())
        else:
            self.summary.setToolTip("")
        if version and not self._addons:
            if self._scan_worker and self._scan_worker.isRunning():
                self.summary.setText(f"正在扫描 Blender {version.version} 的插件目录…"
                                     " 首次扫描自定义目录需要几秒，完成后会自动显示结果。")
            else:
                self.summary.setText("当前版本未找到已安装插件。共享目录中的插件请在「多版本检测」查看。")

    def _actions(self, addon: AddonInfo, enabled: bool | None) -> QWidget:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(5)
        detail = QPushButton("详情")
        detail.setObjectName("ghost")
        detail.clicked.connect(lambda _=False, a=addon: self._open_detail_by_addon(a))
        if enabled is True:
            toggle = QPushButton("禁用")
            toggle.clicked.connect(lambda _=False, a=addon: self.toggle_one(a, False))
        else:
            toggle = QPushButton("启用")
            toggle.clicked.connect(lambda _=False, a=addon: self.toggle_one(a, True))
        toggle.setEnabled(self._state is not None or True)
        remove = QPushButton("卸载")
        remove.setObjectName("ghost")
        remove.setEnabled(not addon.readonly)
        if addon.readonly:
            remove.setToolTip("内置 / 官方仓库插件不允许由本软件卸载")
        remove.clicked.connect(lambda _=False, a=addon: self.uninstall_one(a))
        for button in (detail, toggle, remove):
            row.addWidget(button)
        return box

    # ---------- 多版本兼容标识 ----------
    def _version_chips(self, cells: list[version_matrix.VersionCell]) -> QWidget:
        box = QWidget()
        # 容器不要绘制自己的背景，否则版本标识空出来的位置会出现一块显眼的底色
        box.setStyleSheet("background: transparent;")
        row = QHBoxLayout(box)
        row.setContentsMargins(2, 0, 2, 0)
        row.setSpacing(3)
        # 只显示“确实安装了该插件”的版本；未安装的版本不占位置，避免干扰视线
        visible = [cell for cell in cells if cell.installed]
        if not visible:
            empty = QLabel("—")
            empty.setObjectName("muted")
            empty.setToolTip("没有在已登记的 Blender 版本中检测到该插件安装"
                             if cells else "尚未登记任何 Blender 版本")
            row.addWidget(empty)
        else:
            for cell in visible:
                chip = version_chip(cell.chip_text, cell.color, cell.tooltip())
                chip.clicked.connect(lambda c=cell: self._open_version_cell(c))
                row.addWidget(chip, 0, Qt.AlignVCenter)
        row.addStretch()
        return box

    def _open_version_cell(self, cell: version_matrix.VersionCell) -> None:
        if cell.show_api and cell.api:
            self.window.show_text_dialog("快速 API 预检", [("结果", cell.status_label)], cell.tooltip())
        elif cell.test is not None:
            self.window.show_test_detail(cell.test)
        elif not cell.installed:
            self.ctx.statusMessage.emit(f"Blender {cell.version.version} 中没有安装该插件")
        else:
            self.ctx.statusMessage.emit(
                f"Blender {cell.version.version} 尚未检测；请到“多版本检测”页发起测试")

    # ---------- 选择 ----------
    def _header_clicked(self, section: int) -> None:
        """点击“选择”列表头弹出全选 / 全不选菜单，与多版本检测页保持一致。"""
        if section != 0:
            return
        menu = QMenu(self)
        menu.addAction("全选", lambda: self._check_all(True))
        menu.addAction("全不选", lambda: self._check_all(False))
        header = self.table.horizontalHeader()
        pos = header.mapToGlobal(QPoint(header.sectionViewportPosition(0), header.height()))
        menu.exec(pos)

    def _check_all(self, checked: bool) -> None:
        """勾选/取消勾选当前筛选结果中的所有插件。"""
        self.table.check_all(checked)

    def selected_addons(self) -> list[AddonInfo]:
        checked = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.checkState() == Qt.Checked and row < len(self._filtered):
                checked.append(self._filtered[row])
        if checked:
            return checked
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        return [self._filtered[r] for r in rows if r < len(self._filtered)]

    # ---------- 启用 / 禁用 ----------
    def _toggle_timeout(self) -> float:
        settings = self.ctx.store.settings
        base = float(settings.get("test_timeout", 120) or 120)
        return max(180.0, base * 2)

    def toggle_one(self, addon: AddonInfo, enable: bool) -> None:
        version = self.ctx.current_version()
        if not version:
            return
        if self._worker and self._worker.isRunning():
            QMessageBox.information(self, "请稍候", "上一批操作还在进行。")
            return
        action = "启用" if enable else "禁用"
        plan = addon_toggle.plan(version)
        if plan["mode"] == addon_toggle.MODE_LIVE:
            detail = ("将在你正在运行的 Blender 里直接切换并保存偏好，通常不到 1 秒。\n"
                      "不会另起 Blender 进程。\n\n继续吗？")
        elif plan["mode"] == addon_toggle.MODE_BLOCKED:
            QMessageBox.warning(
                self, "无法直接切换",
                f"Blender 正在运行，但{plan['reason']}。\n\n"
                "为避免覆盖你当前界面的偏好设置，管理器不会另起后台 Blender。\n"
                "可以：① 在这个 Blender 里手动切换；② 关闭该 Blender 后再操作；"
                "③ 到「设置中心 → 实时状态桥接」更新桥接并重启 Blender。")
            return
        else:
            detail = ("该版本 Blender 当前没有运行，将通过后台进程切换，并回读实际状态。\n"
                      "启动时要加载你已启用的插件，插件多时可能需要一两分钟。\n\n继续吗？")
        if QMessageBox.question(
            self, f"{action}插件",
            f"将对 Blender {version.version} {action}插件：\n{addon.name}\n\n{detail}"
        ) != QMessageBox.Yes:
            return
        self._run_toggle_job([addon], version, enable, plan["mode"])

    def batch_toggle(self, enable: bool) -> None:
        version = self.ctx.current_version()
        if not version:
            QMessageBox.information(self, "未选择版本", "请先选择 Blender 版本。")
            return
        targets = self.selected_addons()
        if not targets:
            QMessageBox.information(self, "未选择插件", "请勾选插件，或选中表格行。")
            return
        action = "启用" if enable else "禁用"
        plan = addon_toggle.plan(version)
        if plan["mode"] == addon_toggle.MODE_LIVE:
            detail = (f"将在你正在运行的 Blender 里一次性{action}并保存偏好，通常几秒内完成。\n"
                      "不会另起 Blender 进程，也不会重启你的 Blender。")
        elif plan["mode"] == addon_toggle.MODE_BLOCKED:
            QMessageBox.warning(
                self, "无法直接切换",
                f"Blender 正在运行，但{plan['reason']}。\n\n"
                "为避免覆盖你当前界面的偏好设置，管理器不会另起后台 Blender。\n"
                "可以：① 在这个 Blender 里手动切换；② 关闭该 Blender 后再操作；"
                "③ 到「设置中心 → 实时状态桥接」更新桥接并重启 Blender。")
            return
        else:
            detail = ("该版本 Blender 当前没有运行，只启动一次后台 Blender 处理全部选中插件；"
                      "启动时要加载已启用插件，插件多时耗时较长。")
        if QMessageBox.question(
            self, f"批量{action}",
            f"将对 Blender {version.version} 的 {len(targets)} 个插件执行{action}。\n\n{detail}\n\n继续吗？"
        ) != QMessageBox.Yes:
            return
        self._run_toggle_job(targets, version, enable, plan["mode"])

    def _run_toggle_job(self, targets: list[AddonInfo], version: BlenderVersion, enable: bool,
                        mode: str = "") -> None:
        timeout = self._toggle_timeout()
        log_dir = self.ctx.store.settings.get("log_dir", "")
        action = "启用" if enable else "禁用"
        self._set_busy(True)
        self._task_token = self.window.begin_task(
            f"正在{action}插件", len(targets),
            timeout=max(600.0, timeout * len(targets) + 180.0))
        self._worker = ProgressWorker(
            lambda progress: self._toggle_job(targets, version, enable, timeout, log_dir, progress, mode))
        self._worker.progress.connect(self._on_progress)
        self._worker.done.connect(self._toggle_done)
        self._worker.failed.connect(self._worker_failed)
        self._worker.start()

    def _toggle_job(self, targets, version, enable, timeout, log_dir, progress, mode=""):
        if mode == addon_toggle.MODE_LIVE:
            progress(0, len(targets), "在运行中的 Blender 内部切换，不会重启 Blender…")
        elif mode == addon_toggle.MODE_BLOCKED:
            progress(0, len(targets), "Blender 正在运行，正在确认桥接状态…")
        else:
            progress(0, len(targets), "启动 Blender 并加载已启用插件，可能较慢…")
        used_mode, results = addon_toggle.toggle(version, targets, enable, timeout, log_dir, mode)
        done_text = {addon_toggle.MODE_LIVE: "已在你正在运行的 Blender 内完成",
                     addon_toggle.MODE_BLOCKED: "已取消（未能安全切换）",
                     addon_toggle.MODE_BACKGROUND: "后台 Blender 处理完成"}.get(used_mode, "处理完成")
        progress(len(targets), len(targets), done_text)
        return results

    def _toggle_done(self, results: list) -> None:
        self._set_busy(False)
        token = self._task_token
        self._task_token = None
        version = self.ctx.current_version()
        successes = [x for x in results if x[1].get("ok")]
        failures = [x for x in results if not x[1].get("ok")]
        blocked = [x for x in results if x[1].get("blocked")]
        mode = next((x[1].get("mode") for x in results if x[1].get("mode")), "")
        summary = f"启用/禁用完成：成功 {len(successes)} 个，失败 {len(failures)} 个"
        if mode == addon_toggle.MODE_LIVE:
            summary += "（运行中的 Blender 内完成）"
        elif blocked:
            summary = "未能切换：运行中的 Blender 桥接不可用"
        self.window.end_task(token, message=summary, failed=bool(failures))
        if version:
            # 操作后必须重新取实际状态做验证：Blender 关着读偏好文件，开着直接问运行实例
            self.ctx.invalidate_enabled(version.exe)
            self.ctx.invalidate_addons(version.exe)
            self._addons = addon_scan.installed_only(self.ctx.cached_addons(version) or self._addons)
            self._state = self.ctx.enabled_state(version, self._addons)
            self._state_sig = self._signature(version)
            self._render()
        self.ctx.addonsChanged.emit()
        lines = [f"方式：{addon_toggle.MODE_TEXT.get(mode, mode or '未知')}",
                 f"成功：{len(successes)} 个", f"失败：{len(failures)} 个"]
        durations = [x[1].get("duration_ms") or 0 for x in results]
        if mode == addon_toggle.MODE_LIVE and durations:
            lines.append(f"耗时：{max(durations) / 1000:.2f} 秒")
        for addon, result in failures[:8]:
            lines.append(f"· {addon.name}：{result.get('message', '')}")
        if failures:
            lines.append("\n详细日志可在日志目录中查看。")
        if self._state is not None and self._state.mode == addon_state.MODE_LIVE:
            lines.append("\n已通过实时桥接复核当前运行中的 Blender 状态。")
        QMessageBox.information(self, "操作结果", "\n".join(lines))

    # ---------- 卸载 ----------
    def _allowed_roots(self, version: BlenderVersion) -> list[Path]:
        roots: list[Path] = []
        if version.addons_dir:
            roots.append(Path(version.addons_dir))
        if version.extensions_dir:
            roots.append(Path(version.extensions_dir))
        roots.extend(Path(p) for k, p in (version.repo_dirs or {}).items()
                     if p and k not in ("system", "blender_org"))
        for raw in self.ctx.extra_dirs():
            path = Path(raw)
            if path.name.lower() != "addons" and (path / "addons").is_dir():
                path = path / "addons"
            roots.append(path)
        return [p.resolve() for p in roots if p.exists()]

    def _check_deletable(self, addon: AddonInfo, version: BlenderVersion) -> None:
        if addon.readonly:
            raise ValueError("这是 Blender 内置或官方仓库插件，本软件不允许直接卸载")
        path = Path(addon.path).resolve()
        roots = self._allowed_roots(version)
        if path.parent not in roots:
            raise ValueError("安全保护：插件路径不在所选版本的插件目录或已配置的扫描目录中")
        if not path.exists():
            raise FileNotFoundError("插件路径已经不存在")

    def _shared_versions(self, addon: AddonInfo) -> list[str]:
        """返回物理上共用同一插件路径的版本/共享目录标签。"""
        try:
            path = Path(addon.path).resolve()
        except Exception:
            return []
        labels: list[str] = []
        for version in self.ctx.versions():
            roots = []
            if version.addons_dir:
                roots.append(version.addons_dir)
            roots.extend((version.repo_dirs or {}).values())
            for raw in roots:
                try:
                    root = Path(raw).resolve()
                except Exception:
                    continue
                if path == root or root in path.parents:
                    labels.append(f"Blender {version.short_version}")
                    break
        for raw in self.ctx.extra_dirs():
            try:
                root = Path(raw).resolve()
            except Exception:
                continue
            if root != path and root in path.parents:
                labels.append("共享插件目录")
                break
        return list(dict.fromkeys(labels))

    def _uninstall_scope(self, addon: AddonInfo) -> str:
        shared = self._shared_versions(addon)
        if "共享插件目录" in shared or len(shared) > 1:
            return ("注意：该插件位于共享插件目录，以下版本都会受影响："
                    + "、".join(shared) + "。\n"
                    "移入回收站后，这些版本将暂时无法使用它。")
        return "只影响当前 Blender 版本，不会删除其他版本中的同名插件。"

    def uninstall_one(self, addon: AddonInfo) -> None:
        version = self.ctx.current_version()
        if not version:
            return
        try:
            self._check_deletable(addon, version)
        except Exception as exc:
            QMessageBox.warning(self, "不能卸载", str(exc))
            return
        if QMessageBox.question(
            self, "确认卸载",
            f"确定卸载插件“{addon.name}”吗？\n\n{addon.path}\n\n"
            f"{self._uninstall_scope(addon)}\n"
            "插件会移入同盘回收站。可在顶部「工作台 → 回收站」还原。"
        ) != QMessageBox.Yes:
            return
        try:
            workbench.recycle(self.ctx.store, version, addon, self.ctx.extra_dirs())
            self.ctx.invalidate_enabled()
            self.ctx.invalidate_addons()
            self.ctx.statusMessage.emit(f"已移至回收站 · {addon.name}")
        except Exception as exc:
            QMessageBox.critical(self, "卸载失败", str(exc))
        self._reload()

    def batch_uninstall(self) -> None:
        version = self.ctx.current_version()
        if not version:
            return
        targets = self.selected_addons()
        if not targets:
            QMessageBox.information(self, "未选择插件", "请勾选插件，或选中表格行。")
            return
        valid = []
        problems = []
        for addon in targets:
            try:
                self._check_deletable(addon, version)
                valid.append(addon)
            except Exception as exc:
                problems.append(f"{addon.name}：{exc}")
        if not valid:
            QMessageBox.warning(self, "无法卸载", "\n".join(problems[:10]))
            return
        detail = "\n".join(problems[:10])
        shared = [a.name for a in valid if self._shared_versions(a)]
        shared_line = ""
        if shared:
            shared_line = ("\n其中 " + str(len(shared)) + " 个位于共享插件目录，会被多个版本共用："
                           + "、".join(shared[:6]) + ("…" if len(shared) > 6 else "") + "\n")
        if QMessageBox.question(
            self, "批量卸载",
            f"将移入回收站 · Blender {version.version} 列表中选中的 {len(valid)} 个插件目录/文件。\n"
            f"{shared_line}"
            "可在「工作台 → 回收站」还原。继续吗？",
            ) != QMessageBox.Yes:
            return
        self._set_busy(True)
        self._task_token = self.window.begin_task("正在卸载插件", len(valid), timeout=900)
        self._worker = ProgressWorker(lambda progress: self._uninstall_job(valid, version, progress))
        self._worker.progress.connect(self._on_progress)
        self._worker.done.connect(self._uninstall_done)
        self._worker.failed.connect(self._worker_failed)
        self._worker.start()
        if detail:
            self.ctx.statusMessage.emit("部分插件被跳过：" + detail.replace("\n", "；"))

    def _uninstall_job(self, targets, version, progress):
        results = []
        for index, addon in enumerate(targets, 1):
            try:
                workbench.recycle(self.ctx.store, version, addon, self.ctx.extra_dirs())
                results.append((addon, True, ""))
            except Exception as exc:
                results.append((addon, False, str(exc)))
            progress(index, len(targets), addon.name)
        return results

    def _uninstall_done(self, results: list) -> None:
        self._set_busy(False)
        token = self._task_token
        self._task_token = None
        self.ctx.invalidate_enabled()
        self.ctx.invalidate_addons()
        failed = [r for r in results if not r[1]]
        text = f"移入回收站完成：成功 {len(results) - len(failed)} 个，失败 {len(failed)} 个。"
        self.window.end_task(token, message=text.replace("\n", " "), failed=bool(failed))
        if failed:
            text += "\n" + "\n".join(f"· {r[0].name}：{r[2]}" for r in failed[:8])
        QMessageBox.information(self, "卸载结果", text)
        self._reload()

    # ---------- 详情 ----------
    def _open_detail(self, row: int, _column: int) -> None:
        if row < len(self._filtered):
            self._open_detail_by_addon(self._filtered[row])

    def _open_detail_by_addon(self, addon: AddonInfo) -> None:
        version = self.ctx.current_version()
        test = self.ctx.test_for(addon, version)
        cells = self.ctx.multi_version_cells(addon)
        rows = [
            ("名称", addon.name),
            ("模块", addon.module),
            ("类型", addon.type_label + (f"（仓库：{addon.repo}）" if addon.repo else "")),
            ("版本", addon.version),
            ("作者 / 维护者", addon.author or "—"),
            ("分类", addon.category),
            ("Blender 声明", f"最低 {addon.blender_min or '—'} / 最高 {addon.blender_max or '—'}"),
            ("元信息来源", addon.source),
            ("安装路径", addon.path),
            ("文件数量 / 大小", f"{addon.file_count} 个 / {addon.size_bytes / 1024:.0f} KB"),
            ("是否内置", "是（只读）" if addon.readonly else "否"),
            ("启用状态", self._enabled_text(addon)),
            ("多版本安装检测", version_matrix.summarize_cells(cells)),
            ("最近测试", f"{test.status_label} · {format_time(test.tested_at)} · {test.message}" if test else "无测试记录"),
        ]
        locations = "\n".join(
            f"Blender {cell.short}（{cell.version.version}）："
            + ("；".join(cell.paths) if cell.paths else "未安装")
            for cell in cells)
        long_text = ((addon.description or "（插件未提供描述）")
                     + "\n\n多版本安装位置：\n" + (locations or "（未登记 Blender 版本）")
                     + "\n\n测试日志：" + (test.log_path if test and test.log_path else "（暂无）"))
        self.window.show_text_dialog(f"插件详情 · {addon.name}", rows, long_text=long_text,
                                     long_title="描述与日志位置",
                                     log_path=test.log_path if test else "",
                                     path_to_open=addon.path)

    def _source_text(self) -> str:
        state = self._state
        if state is None:
            return "状态未知"
        if state.mode == addon_state.MODE_LIVE:
            info = state.instance or {}
            return f"实时状态 · Blender {info.get('version', '')} 运行中（PID {info.get('pid', '?')}）"
        if state.mode == addon_state.MODE_SAVED:
            stamp = f"偏好文件 {format_time(state.mtime)}" if state.mtime else "偏好文件"
            return f"已保存状态 · {stamp}"
        if state.mode == addon_state.MODE_LIVE_FAILED:
            return f"⚠ 实时连接失败：{state.live_error}"
        return f"⚠ 状态未知：{state.note}"

    def _source_tooltip(self) -> str:
        state = self._state
        if state is None:
            return ""
        lines = []
        if state.mode == addon_state.MODE_LIVE:
            info = state.instance or {}
            lines.append(f"状态来源：正在运行的 Blender（PID {info.get('pid', '?')}，"
                         f"版本 {info.get('version', '')}）")
            lines.append("读取的是 Blender 内存里当前启用的模块，未保存偏好也能同步。")
            if state.prefs_path:
                lines.append(f"已保存的偏好文件：{state.prefs_path}")
        elif state.mode == addon_state.MODE_SAVED:
            lines.append(f"状态来源：{state.prefs_path or '（未找到 userpref.blend）'}")
            lines.append("Blender 未运行：读取该版本保存的偏好文件，"
                         "在 Blender 里改了但没保存偏好时，这里不会变化。")
        elif state.mode == addon_state.MODE_LIVE_FAILED:
            lines.append("状态来源：Blender 正在运行，但实时查询失败")
            lines.append(f"原因：{state.live_error}")
            lines.append("为避免误导，不显示旧的保存状态。可点右上角“实时桥接”检查安装，"
                         "或关闭 Blender 后查看已保存状态。")
        else:
            lines.append(f"状态未知：{state.note}")
            lines.append("偏好文件缺失、损坏或被压缩时不猜测启用状态。")
        return "\n".join(lines)

    def show_bridge_dialog(self) -> None:
        version = self.ctx.current_version()
        if not version:
            QMessageBox.information(self, "未选择版本", "请先选择 Blender 版本。")
            return
        installed = live_bridge.installed(version)
        running = live_bridge.is_running(version)
        instances = live_bridge.alive_instances(version)
        reply = live_bridge.query(version, use_cache=False) if running else {}
        if running and reply.get("ok"):
            live_text = f"已连接实时桥接，读取到 {len(reply.get('modules') or [])} 个启用插件。"
        elif running:
            live_text = "Blender 正在运行，但未连上实时桥接：" + str(reply.get("error") or "")
        else:
            live_text = "该版本 Blender 当前未运行，状态来自已保存的 userpref.blend。"
        detail = [
            f"版本：Blender {version.version}",
            f"可执行文件：{version.exe}",
            f"桥接文件：{live_bridge.bridge_path(version) or '（缺少 scripts 目录信息）'}",
            f"安装状态：{'已安装' if installed else '未安装'}",
            f"运行状态：{'运行中（注册实例 %d 个）' % len(instances) if running else '未运行'}",
            f"实时连接：{live_text}",
            "",
            "说明：桥接只写在各版本 <scripts>/startup 目录，不在插件列表里，也不改任何启用状态；"
            "只监听 127.0.0.1。安装后需要重启对应版本的 Blender 才会生效。",
        ]
        box = QMessageBox(self)
        box.setWindowTitle("实时状态桥接")
        box.setIcon(QMessageBox.Information)
        box.setText("Blender 运行时，管理器读取运行中实例的真实启用状态。")
        box.setDetailedText("\n".join(detail))
        install_button = box.addButton("安装 / 更新桥接", QMessageBox.ActionRole)
        remove_button = box.addButton("移除桥接", QMessageBox.DestructiveRole) if installed else None
        save_button = None
        if running and instances:
            save_button = box.addButton("让 Blender 保存偏好", QMessageBox.ActionRole)
        box.addButton("关闭", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is install_button:
            ok, message = live_bridge.install(version)
            QMessageBox.information(self, "实时桥接", message)
        elif remove_button is not None and clicked is remove_button:
            ok, message = live_bridge.remove(version)
            QMessageBox.information(self, "实时桥接", message)
        elif save_button is not None and clicked is save_button:
            ok, message = live_bridge.save_prefs(version)
            if ok:
                self.ctx.invalidate_enabled(version.exe)
                self._reload()
            QMessageBox.information(self, "保存偏好", message)

    def _enabled_text(self, addon: AddonInfo) -> str:
        enabled = self._state.is_enabled(addon.module) if self._state else None
        return "—" if enabled is None else ("已启用" if enabled else "未启用")

    def open_addon_dir(self) -> None:
        version = self.ctx.current_version()
        if not version:
            return
        path = version.addons_dir or version.extensions_dir
        if path:
            open_path(path)

    # ---------- 状态 ----------
    def _set_busy(self, busy: bool, message: str = "") -> None:
        self.refresh_button.setEnabled(not busy)
        self.add_dir_button.setEnabled(not busy)
        self.enable_button.setEnabled(not busy)
        self.disable_button.setEnabled(not busy)
        self.uninstall_button.setEnabled(not busy)
        self.snapshot_button.setEnabled(not busy)
        self.bridge_button.setEnabled(not busy)
        if message and busy:
            self.window.show_busy(message)

    def _on_progress(self, done: int, total: int, label: str) -> None:
        self.window.update_task(self._task_token, done=done, total=total, label=label)

    def _worker_failed(self, message: str, trace: str) -> None:
        self._set_busy(False)
        self.window.fail_task(self._task_token, f"操作失败：{message}")
        self._task_token = None
        QMessageBox.critical(self, "操作失败", f"{message}\n\n{trace[-1200:]}")
