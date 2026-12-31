"""备份与迁移页：单/批/全量备份、恢复、跨版本迁移。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QPushButton, QTableWidget, QTableWidgetItem, QTabWidget,
                               QVBoxLayout, QWidget)

from app.context import AppContext
from app.core import backup as backup_core, addon_scan
from app.core.installer import install_root
from app.models import (STATUS_COLORS, STATUS_LABELS, AddonInfo, BackupRecord,
                        BlenderVersion, format_time)
from app.ui.message_box import QMessageBox
from app.ui.pages import BasePage
from app.ui.widgets import (QComboBox, SectionTitle, format_bytes, make_item, muted, open_path,
                            setup_table, status_item)
from app.workers.tasks import FunctionWorker, ProgressWorker


class BackupPage(BasePage):
    def __init__(self, ctx: AppContext, window):
        super().__init__(ctx, window)
        self._worker: ProgressWorker | None = None
        self._task_token: int | None = None
        self._migration_items: list[backup_core.MigrationItem] = []
        self._picker_addons: list[AddonInfo] = []
        self._picker_fill_token = 0
        self._picker_fill_row = 0
        self._picker_fill_checked: set[str] = set()
        self._scan_worker: FunctionWorker | None = None
        self._scan_version = ""
        self._sync_key = None
        self._backup_key = None
        self._shown_once = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(SectionTitle("插件备份与迁移"))
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        self._build_backup_tab()
        self._build_restore_tab()
        self._build_migrate_tab()
        self.ctx.versionsChanged.connect(self._sync_combos)
        self.ctx.addonsChanged.connect(self.fill_picker)

    # ---------- 备份 ----------
    def _build_backup_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 10, 12, 12)
        top = QHBoxLayout()
        self.backup_all = QPushButton("备份当前版本全部插件")
        self.backup_all.clicked.connect(lambda: self.do_backup(all_addons=True))
        self.backup_selected = QPushButton("备份选中插件")
        self.backup_selected.setObjectName("ghost")
        self.backup_selected.clicked.connect(lambda: self.do_backup(all_addons=False))
        self.backup_folder_button = QPushButton("打开备份目录")
        self.backup_folder_button.setObjectName("ghost")
        self.backup_folder_button.clicked.connect(lambda: open_path(self.ctx.store.settings.get("backup_dir", "")))
        top.addWidget(self.backup_all)
        top.addWidget(self.backup_selected)
        top.addWidget(self.backup_folder_button)
        top.addStretch()
        layout.addLayout(top)
        layout.addWidget(muted("备份以 ZIP 保存插件目录与 bm_backup.json 元信息，可在“恢复”页还原到任意已登记版本。"
                               "备份目录可在设置中心修改。"))
        self.reminder = muted("")
        self.reminder.setVisible(False)
        layout.addWidget(self.reminder)

        # 当前版本已安装插件：直接在本页勾选，不再弹出二级选择窗口
        picker_head = QHBoxLayout()
        picker_title = QLabel("当前版本已安装插件")
        picker_title.setObjectName("cardTitle")
        picker_head.addWidget(picker_title)
        self.picker_count = muted("")
        picker_head.addWidget(self.picker_count)
        picker_head.addStretch()
        self.picker_search = QLineEdit()
        self.picker_search.setPlaceholderText("搜索插件名称 / 模块 / 分类")
        self.picker_search.setClearButtonEnabled(True)
        self.picker_search.setMinimumWidth(240)
        self.picker_search.textChanged.connect(self._filter_picker)
        picker_head.addWidget(self.picker_search)
        self.picker_all = QPushButton("全选")
        self.picker_all.setObjectName("ghost")
        self.picker_all.clicked.connect(lambda: self._check_picker(True))
        self.picker_none = QPushButton("全不选")
        self.picker_none.setObjectName("ghost")
        self.picker_none.clicked.connect(lambda: self._check_picker(False))
        picker_head.addWidget(self.picker_all)
        picker_head.addWidget(self.picker_none)
        layout.addLayout(picker_head)

        self.picker_table = QTableWidget(0, 5)
        self.picker_table.setHorizontalHeaderLabels(
            ["选择", "插件名称", "版本", "类型", "分类"])
        setup_table(self.picker_table, row_height=34)
        header = self.picker_table.horizontalHeader()
        header.resizeSection(0, 44)
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        for col in (2, 3, 4):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
        header.resizeSection(2, 90)
        header.resizeSection(3, 96)
        header.setStretchLastSection(True)
        self.picker_table.setMinimumHeight(150)
        self.picker_table.itemChanged.connect(self._on_picker_item_changed)
        layout.addWidget(self.picker_table, 1)

        self.backup_table = QTableWidget(0, 7)
        self.backup_table.setHorizontalHeaderLabels(
            ["备份时间", "插件", "插件版本", "类型", "来源 Blender", "大小", "备注"])
        setup_table(self.backup_table)
        backup_header = self.backup_table.horizontalHeader()
        backup_header.setMinimumSectionSize(60)
        for col in range(6):
            backup_header.setSectionResizeMode(col, QHeaderView.Interactive)
        backup_header.setSectionResizeMode(6, QHeaderView.Stretch)
        backup_header.resizeSection(0, 150)
        backup_header.resizeSection(1, 150)
        backup_header.resizeSection(2, 100)
        backup_header.resizeSection(3, 90)
        backup_header.resizeSection(4, 150)
        backup_header.resizeSection(5, 90)
        backup_header.setStretchLastSection(True)
        self.backup_table.cellDoubleClicked.connect(self._open_backup_detail)
        layout.addWidget(self.backup_table, 1)
        actions = QHBoxLayout()
        detail = QPushButton("查看详情")
        detail.setObjectName("ghost")
        detail.clicked.connect(self._open_selected_backup)
        remove = QPushButton("删除记录")
        remove.setObjectName("ghost")
        remove.clicked.connect(self._delete_record)
        actions.addStretch()
        actions.addWidget(detail)
        actions.addWidget(remove)
        layout.addLayout(actions)
        self.tabs.addTab(page, "备份")

    def do_backup(self, all_addons: bool, preselected: list[str] | None = None) -> None:
        version = self.ctx.current_version()
        if not version:
            QMessageBox.information(self, "未选择版本", "请先选择 Blender 版本。")
            return
        addons = self.ctx.addons(version)
        if not addons:
            QMessageBox.information(self, "没有插件", "当前版本没有可备份的插件。")
            return
        if all_addons:
            targets = [a for a in addons if not a.readonly]
            if not targets:
                QMessageBox.information(self, "没有可备份插件", "当前版本只有内置插件，已跳过。")
                return
        else:
            if preselected:
                self.fill_picker()
                self._check_modules(set(preselected))
            targets = self.selected_picker_addons()
            if not targets:
                QMessageBox.information(self, "未选择插件",
                                        "请先在“当前版本已安装插件”列表中勾选要备份的插件。")
                return
        if QMessageBox.question(self, "开始备份",
                                f"将备份 Blender {version.version} 的 {len(targets)} 个插件到：\n"
                                f"{self.ctx.store.settings.get('backup_dir', '')}\n\n继续吗？") != QMessageBox.Yes:
            return
        backup_dir = self.ctx.store.settings.get("backup_dir", "")
        self._run_progress(lambda progress: self._backup_job(targets, version, backup_dir, progress),
                           "正在备份插件…")

    def prepare_backup(self, modules: list[str], online: list[dict] | None = None) -> None:
        """从偏好快照提醒跳转过来：在备份面板中直接勾选需要备份的插件。"""
        self.tabs.setCurrentIndex(0)
        version = self.ctx.current_version()
        modules = [m for m in modules if m]
        online = online or []
        wanted = set(modules)
        targets = []
        if version is not None and modules:
            targets = [addon for addon in self.ctx.addons(version)
                       if addon.module in wanted and not addon.readonly]
        text = "来自偏好设置快照的提醒："
        if targets:
            text += (f"{len(targets)} 个第三方插件位于 Blender 安装目录内，"
                     "替换版本时会丢失，已在下方选择面板中勾选。")
        elif modules:
            text += (f"设置快照记录了 {len(modules)} 个需要备份的插件，"
                     "但当前版本没有找到对应文件，可能已被删除；如仍需要请手动重新安装后备份。")
        else:
            text += "该设置快照没有需要备份的本地插件文件。"
        if online:
            names = "、".join(str(item.get("name", "")) for item in online[:8] if item.get("name"))
            text += (f"\n另有 {len(online)} 个 Blender 官方在线扩展无需备份文件；"
                     f"恢复设置快照后可在 Blender 的“获取扩展”中搜索名称重新安装：{names}")
        self.reminder.setText(text)
        self.reminder.setVisible(True)
        if not targets:
            return
        names = [addon.module for addon in targets]
        self.fill_picker()
        self._check_modules(set(names))

    # ---------- 内嵌插件选择 ----------
    def fill_picker(self, *_args) -> None:
        """按当前 Blender 版本加载插件清单。

        插件目录扫描实测约需 2 秒（插件较多或自定义目录在机械盘时更久），
        首次进入本页时放到后台线程执行，界面先显示“正在读取…”，避免切页卡顿。
        """
        version = self.ctx.current_version()
        if version is None:
            self._apply_picker([])
            return
        cached = self.ctx.cached_addons(version)
        if cached is not None:
            self._apply_picker(cached)
            return
        self._apply_picker([])
        self.picker_count.setText("正在读取插件清单…")
        if self._scan_worker is not None and self._scan_worker.isRunning():
            return
        self._scan_version = version.exe.lower()
        self._scan_worker = FunctionWorker(self.ctx.addons, version, True)
        self._scan_worker.done.connect(self._on_picker_scanned)
        self._scan_worker.failed.connect(self._on_picker_scan_failed)
        self._scan_worker.start()

    def _on_picker_scanned(self, addons) -> None:
        version = self.ctx.current_version()
        if version is not None and version.exe.lower() != self._scan_version:
            return  # 扫描期间切换了版本，丢弃过期结果
        self._apply_picker(list(addons or []))

    def _on_picker_scan_failed(self, message, trace) -> None:
        self.picker_count.setText("插件清单读取失败，请稍后重试")

    def _apply_picker(self, addons: list[AddonInfo]) -> None:
        """把插件清单分块写入表格，保留已有勾选项，避免一次性建表卡顿。"""
        checked = {addon.module for addon in self.selected_picker_addons()}
        self._picker_addons = addons
        self._picker_fill_token += 1
        token = self._picker_fill_token
        self._picker_fill_checked = checked
        self._picker_fill_row = 0
        table = self.picker_table
        header = table.horizontalHeader()
        # 填充期间改用 Fixed 列宽，避免 ResizeToContents 反复重算整表宽度
        for col in range(table.columnCount()):
            header.setSectionResizeMode(col, QHeaderView.Fixed)
        table.blockSignals(True)
        table.setUpdatesEnabled(False)
        table.setRowCount(len(addons))
        table.setUpdatesEnabled(True)
        table.blockSignals(False)
        if not addons:
            self._finish_picker_fill()
            return
        self.picker_count.setText(f"正在加载 {len(addons)} 个插件…")
        QTimer.singleShot(0, lambda: self._fill_picker_chunk(token))

    def _fill_picker_chunk(self, token: int, size: int = 60) -> None:
        if token != self._picker_fill_token:
            return
        table = self.picker_table
        addons = self._picker_addons
        start = self._picker_fill_row
        end = min(start + size, len(addons))
        table.blockSignals(True)
        table.setUpdatesEnabled(False)
        for row in range(start, end):
            addon = addons[row]
            check = QTableWidgetItem("")
            if addon.readonly:
                # 内置插件不可备份，但仍显示一个不可勾选的复选框，避免看起来“缺一块”
                check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                check.setCheckState(Qt.Unchecked)
                check.setToolTip("Blender 内置插件无需备份")
            else:
                check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                check.setCheckState(
                    Qt.Checked if addon.module in self._picker_fill_checked else Qt.Unchecked)
            table.setItem(row, 0, check)
            table.setItem(row, 1, make_item(addon.name, tooltip=addon.module))
            table.setItem(row, 2, make_item(addon.version or "未知"))
            table.setItem(row, 3, make_item(addon.type_label))
            table.setItem(row, 4, make_item(addon.category or "未分类"))
        table.setUpdatesEnabled(True)
        table.blockSignals(False)
        self._picker_fill_row = end
        if end < len(addons):
            QTimer.singleShot(0, lambda: self._fill_picker_chunk(token))
        else:
            self._finish_picker_fill()

    def _finish_picker_fill(self) -> None:
        header = self.picker_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        for col in (2, 3, 4):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
        self.picker_count.setText(f"共 {len(self._picker_addons)} 个")
        self._filter_picker(self.picker_search.text())

    def _on_picker_item_changed(self, item: QTableWidgetItem) -> None:
        """内置插件的复选框只做展示，被点击后立即恢复为未勾选。"""
        if item.column() != 0:
            return
        row = item.row()
        if row >= len(self._picker_addons) or not self._picker_addons[row].readonly:
            return
        if item.checkState() != Qt.Unchecked:
            self.picker_table.blockSignals(True)
            item.setCheckState(Qt.Unchecked)
            self.picker_table.blockSignals(False)

    def _filter_picker(self, query: str) -> None:
        query = (query or "").strip().lower()
        self.picker_table.setUpdatesEnabled(False)
        for row, addon in enumerate(self._picker_addons):
            if not query:
                self.picker_table.setRowHidden(row, False)
                continue
            text = f"{addon.name} {addon.module} {addon.category}".lower()
            self.picker_table.setRowHidden(row, query not in text)
        self.picker_table.setUpdatesEnabled(True)

    def _check_picker(self, checked: bool) -> None:
        state = Qt.Checked if checked else Qt.Unchecked
        self.picker_table.setUpdatesEnabled(False)
        for row, addon in enumerate(self._picker_addons):
            if addon.readonly or self.picker_table.isRowHidden(row):
                continue
            item = self.picker_table.item(row, 0)
            if item is not None:
                item.setCheckState(state)
        self.picker_table.setUpdatesEnabled(True)

    def _check_modules(self, modules: set[str]) -> None:
        for row, addon in enumerate(self._picker_addons):
            if addon.readonly:
                continue
            item = self.picker_table.item(row, 0)
            if item is not None:
                item.setCheckState(Qt.Checked if addon.module in modules else Qt.Unchecked)

    def selected_picker_addons(self) -> list[AddonInfo]:
        result = []
        for row, addon in enumerate(self._picker_addons):
            if addon.readonly:
                continue
            item = self.picker_table.item(row, 0)
            if item is not None and item.checkState() == Qt.Checked:
                result.append(addon)
        return result

    def _backup_job(self, targets, version, backup_dir, progress):
        records = []
        failures = []
        for index, addon in enumerate(targets, 1):
            progress(index - 1, len(targets), addon.name)
            try:
                records.append(backup_core.backup_addon(addon, version, backup_dir))
            except Exception as exc:
                failures.append(f"{addon.name}：{exc}")
            progress(index, len(targets), addon.name)
        return {"records": records, "failures": failures}

    def _backup_done(self, result: dict) -> None:
        self.hide_busy()
        for record in result.get("records", []):
            if isinstance(record, BackupRecord):
                self.ctx.store.add_backup(record)
        self.fill_backups()
        text = f"备份完成：{len(result.get('records', []))} 个。"
        if result.get("failures"):
            text += "\n\n失败：\n" + "\n".join(result["failures"][:8])
        QMessageBox.information(self, "备份结果", text)

    def fill_backups(self) -> None:
        records = sorted(self.ctx.store.backups, key=lambda r: r.created_at, reverse=True)
        key = tuple((record.id, float(record.created_at or 0),
                     int(record.size_bytes or 0), record.note)
                    for record in records)
        if key == self._backup_key:
            return
        self._backup_key = key
        self._records = records
        table = self.backup_table
        header = table.horizontalHeader()
        for col in range(table.columnCount()):
            header.setSectionResizeMode(col, QHeaderView.Fixed)
        table.blockSignals(True)
        table.setUpdatesEnabled(False)
        header.setUpdatesEnabled(False)
        table.setRowCount(len(records))
        for row, record in enumerate(records):
            table.setItem(row, 0, make_item(format_time(record.created_at)))
            table.setItem(row, 1, make_item(record.addon_name, tooltip=record.module))
            table.setItem(row, 2, make_item(record.addon_version))
            table.setItem(row, 3, make_item(record.kind))
            table.setItem(row, 4, make_item(record.blender_version))
            table.setItem(row, 5, make_item(format_bytes(record.size_bytes)))
            table.setItem(row, 6, make_item(record.note or "—", tooltip=record.archive_path))
        table.setUpdatesEnabled(True)
        header.setUpdatesEnabled(True)
        table.blockSignals(False)
        for col in range(6):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
        header.setSectionResizeMode(6, QHeaderView.Stretch)
        self.backup_count = len(records)

    def _open_backup_detail(self, row: int, _column: int) -> None:
        records = getattr(self, "_records", [])
        if row >= len(records):
            return
        record = records[row]
        rows = [
            ("插件", f"{record.addon_name}（{record.module}）"),
            ("版本", record.addon_version),
            ("类型", record.kind),
            ("来源 Blender", record.blender_version),
            ("备份时间", format_time(record.created_at)),
            ("大小", format_bytes(record.size_bytes)),
            ("原始路径", record.source_path),
            ("备份文件", record.archive_path),
            ("备注", record.note or "—"),
        ]
        self.window.show_text_dialog("备份详情", rows, path_to_open=record.archive_path)

    def _open_selected_backup(self) -> None:
        indexes = self.backup_table.selectedIndexes()
        if indexes:
            self._open_backup_detail(indexes[0].row(), indexes[0].column())

    def _delete_record(self) -> None:
        indexes = self.backup_table.selectedIndexes()
        if not indexes:
            return
        row = indexes[0].row()
        records = getattr(self, "_records", [])
        if row >= len(records):
            return
        record = records[row]
        if QMessageBox.question(self, "删除备份",
                                f"删除这条备份记录？\n{record.addon_name} · {format_time(record.created_at)}\n\n"
                                "选择“是”时会同时删除备份 ZIP 文件。") != QMessageBox.Yes:
            return
        try:
            if Path(record.archive_path).exists():
                Path(record.archive_path).unlink()
        except Exception as exc:
            QMessageBox.warning(self, "删除文件失败", str(exc))
        self.ctx.store.remove_backup_record(record.id)
        self.fill_backups()
        self._sync_combos()

    # ---------- 恢复 ----------
    def _build_restore_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 10, 12, 12)
        row = QHBoxLayout()
        row.addWidget(QLabel("备份"))
        self.restore_backup_combo = QComboBox()
        self.restore_backup_combo.setMinimumWidth(420)
        row.addWidget(self.restore_backup_combo, 1)
        row.addWidget(QLabel("恢复到"))
        self.restore_version_combo = QComboBox()
        row.addWidget(self.restore_version_combo)
        self.restore_button = QPushButton("恢复备份")
        self.restore_button.clicked.connect(self.do_restore)
        row.addWidget(self.restore_button)
        layout.addLayout(row)
        self.restore_info = muted("选择一条备份记录，程序会校验备份包、自动备份目标位置原有插件，再写入目标版本。")
        layout.addWidget(self.restore_info)
        self.restore_log = QLabel("")
        self.restore_log.setWordWrap(True)
        self.restore_log.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.restore_log)
        layout.addStretch()
        self.tabs.addTab(page, "恢复")

    def do_restore(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        record = self.restore_backup_combo.currentData()
        version_exe = self.restore_version_combo.currentData()
        if not record or not version_exe:
            QMessageBox.information(self, "缺少信息", "请选择备份记录与目标 Blender 版本。")
            return
        version = next((v for v in self.ctx.versions() if v.exe == version_exe), None)
        if not version:
            return
        try:
            root = install_root(version, record.kind)
        except ValueError as exc:
            QMessageBox.warning(self, "无法恢复", str(exc))
            return
        if QMessageBox.question(
            self, "恢复备份",
            f"把“{record.addon_name}”恢复到 Blender {version.version}？\n\n"
            f"备份时间：{format_time(record.created_at)}\n"
            f"目标：{root}\n\n"
            "目标位置同名插件会先自动备份。") != QMessageBox.Yes:
            return
        backup_dir = self.ctx.store.settings.get("backup_dir", "")
        self._task_token = self.window.begin_task("正在恢复备份", 0, timeout=900)
        self._worker = FunctionWorker(backup_core.restore_backup, record, version, backup_dir,
                                      self.ctx.store.add_backup)
        self._worker.done.connect(self._restore_done)
        self._worker.failed.connect(self._worker_failed)
        self._worker.start()

    def _restore_done(self, result: dict) -> None:
        self.hide_busy()
        safety = result.get("safety_backup")
        if result.get("ok"):
            self.restore_log.setText(f"{result.get('message', '')}\n"
                                     f"{'恢复前安全备份：' + safety['archive_path'] if safety else ''}")
            self.ctx.invalidate_enabled()
            self.ctx.invalidate_addons()
            QMessageBox.information(self, "恢复完成", result.get("message", "恢复完成"))
        else:
            self.restore_log.setText(result.get("message", "恢复失败"))
            QMessageBox.critical(self, "恢复失败", result.get("message", "恢复失败"))
        self.fill_backups()

    # ---------- 迁移 ----------
    def _build_migrate_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 10, 12, 12)
        row = QHBoxLayout()
        row.addWidget(QLabel("源版本"))
        self.source_combo = QComboBox()
        row.addWidget(self.source_combo)
        row.addWidget(QLabel("目标版本"))
        self.target_combo = QComboBox()
        row.addWidget(self.target_combo)
        self.scan_migration = QPushButton("扫描源版本插件")
        self.scan_migration.clicked.connect(self.load_migration)
        row.addWidget(self.scan_migration)
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(muted("迁移只读取源版本、复制到目标版本，不会移动源文件。默认不勾选任何插件；"
                               "开始迁移前会把目标位置同名插件自动备份，单个插件失败时自动回滚该插件。"))

        self.migration_table = QTableWidget(0, 6)
        self.migration_table.setHorizontalHeaderLabels(
            ["选择", "插件名称", "版本", "类型", "目标版本兼容性", "目标位置"])
        setup_table(self.migration_table, row_height=36)
        layout.addWidget(self.migration_table, 1)

        actions = QHBoxLayout()
        check_all = QPushButton("全选")
        check_all.setObjectName("ghost")
        check_all.clicked.connect(lambda: self._check_migration(True))
        check_none = QPushButton("全不选")
        check_none.setObjectName("ghost")
        check_none.clicked.connect(lambda: self._check_migration(False))
        self.migrate_button = QPushButton("开始迁移")
        self.migrate_button.clicked.connect(self.do_migrate)
        actions.addWidget(check_all)
        actions.addWidget(check_none)
        actions.addStretch()
        actions.addWidget(self.migrate_button)
        layout.addLayout(actions)
        self.migration_result = muted("")
        layout.addWidget(self.migration_result)
        self.tabs.addTab(page, "跨版本迁移")

        self._migration_pair = None
        self._migration_scan = None
        for combo in (self.source_combo, self.target_combo):
            combo.currentIndexChanged.connect(self._reset_migration)

    def _reset_migration(self, *_):
        self._migration_pair = None
        self._migration_items.clear()
        self.migration_table.setRowCount(0)
        self.migration_result.setText("选择版本后请重新扫描。")

    def _test_map(self, target):
        tests = {}
        for test in self.ctx.store.tests_for_version(target.version):
            if test.exe.lower() == target.exe.lower():
                tests.setdefault(test.module, test)
        return {i.addon.module: t for i in self._migration_items
                if (t := tests.get(i.addon.module)) and not t.stale and
                t.fingerprint and t.fingerprint == i.addon.fingerprint}

    def load_migration(self) -> None:
        source = next((v for v in self.ctx.versions() if v.exe == self.source_combo.currentData()), None)
        target = next((v for v in self.ctx.versions() if v.exe == self.target_combo.currentData()), None)
        if not source or not target:
            QMessageBox.information(self, "缺少版本", "请选择源版本与目标版本。")
            return
        if source.exe.lower() == target.exe.lower():
            QMessageBox.information(self, "版本相同", "源版本与目标版本不能相同。")
            return
        if self._migration_scan and self._migration_scan.isRunning():
            return
        self._reset_migration()
        extra = self.ctx.extra_dirs()
        self.migration_result.setText("正在扫描源版本…")
        self._migration_scan = FunctionWorker(lambda: (source, target, backup_core.plan_migration(
            source, target, addon_scan.scan_version(source, extra))))
        self._migration_scan.done.connect(self._migration_ready)
        self._migration_scan.failed.connect(lambda msg, _: self.migration_result.setText(msg))
        self._migration_scan.start()

    def _migration_ready(self, result):
        source, target, items = result
        if (source.exe, target.exe) != (self.source_combo.currentData(), self.target_combo.currentData()):
            return
        self._migration_pair = source, target
        self._migration_items = items
        tests = self._test_map(target)
        self.migration_table.setRowCount(len(self._migration_items))
        for row, item in enumerate(self._migration_items):
            check = QTableWidgetItem("")
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            check.setCheckState(Qt.Unchecked)
            if item.status == "blocked":
                check.setFlags(Qt.ItemIsEnabled)
            self.migration_table.setItem(row, 0, check)
            self.migration_table.setItem(row, 1, make_item(item.addon.name, tooltip=item.addon.module))
            self.migration_table.setItem(row, 2, make_item(item.addon.version))
            self.migration_table.setItem(row, 3, make_item(item.addon.type_label))
            test = tests.get(item.addon.module)
            if test:
                label = STATUS_LABELS.get(test.status, test.status)
                if test.stale:
                    label += "（可能失效）"
                self.migration_table.setItem(row, 4, status_item(
                    label, STATUS_COLORS.get(test.status, "#7c8ba1")))
            else:
                self.migration_table.setItem(row, 4, status_item("未测试", "#f2c14e"))
            self.migration_table.setItem(row, 5, make_item(item.target_path or item.message,
                                                           tooltip=item.message))
        self.migration_result.setText(f"源版本共 {len(self._migration_items)} 个插件；默认不勾选。")

    def _check_migration(self, checked: bool) -> None:
        for row in range(self.migration_table.rowCount()):
            item = self.migration_table.item(row, 0)
            if item and item.flags() & Qt.ItemIsUserCheckable:
                item.setCheckState(Qt.Checked if checked else Qt.Unchecked)

    def do_migrate(self) -> None:
        source = next((v for v in self.ctx.versions() if v.exe == self.source_combo.currentData()), None)
        target = next((v for v in self.ctx.versions() if v.exe == self.target_combo.currentData()), None)
        if not source or not target:
            QMessageBox.information(self, "缺少版本", "请选择源版本与目标版本。")
            return
        if self._worker and self._worker.isRunning():
            return
        if self._migration_pair != (source, target) or source.exe.lower() == target.exe.lower():
            self._reset_migration()
            return
        selected = []
        for row, item in enumerate(self._migration_items):
            cell = self.migration_table.item(row, 0)
            if cell and cell.checkState() == Qt.Checked and item.status != "blocked":
                selected.append(item.addon)
        if not selected:
            QMessageBox.information(self, "未选择插件", "请勾选要迁移的插件，程序不会默认迁移全部。")
            return
        tests = self._test_map(target)
        untested = [a for a in selected if a.module not in tests]
        failed = [a for a in selected if a.module in tests and tests[a.module].status != "success"]
        roots = "\n".join(sorted({str(install_root(target, a.kind)) for a in selected}))
        warning = ""
        if untested:
            warning += f"\n· {len(untested)} 个插件在目标版本尚未测试"
        if failed:
            warning += f"\n· {len(failed)} 个插件在目标版本测试失败或异常"
        if warning and QMessageBox.question(
            self, "兼容性提示",
            f"以下插件存在兼容风险：{warning}\n\n仍要继续迁移吗？") != QMessageBox.Yes:
            return
        if QMessageBox.question(
            self, "确认迁移",
            f"将 {len(selected)} 个插件从 Blender {source.version} 复制到 Blender {target.version}。\n\n"
            f"目标目录\n{roots}\n同名插件会先备份。继续吗？") != QMessageBox.Yes:
            return
        backup_dir = self.ctx.store.settings.get("backup_dir", "")
        log_dir = self.ctx.store.settings.get("log_dir", "")
        self._task_token = self.window.begin_task("正在迁移插件", 0, timeout=1800)
        self._worker = FunctionWorker(backup_core.migrate, source, target, selected, backup_dir,
                                      self.ctx.store.add_backup, log_dir)
        self._worker.done.connect(self._migrate_done)
        self._worker.failed.connect(self._worker_failed)
        self._worker.start()

    def _migrate_done(self, result: dict) -> None:
        self.hide_busy()
        lines = [f"迁移完成：成功 {result.get('success', 0)}，失败 {result.get('failed', 0)}。"]
        for entry in result.get("results", []):
            prefix = "成功" if entry.get("ok") else "失败"
            lines.append(f"· [{prefix}] {entry.get('name')}：{entry.get('message')}")
        if result.get("log_path"):
            lines.append(f"\n日志：{result['log_path']}")
        self._reset_migration()
        self.migration_result.setText(lines[0])
        self.ctx.invalidate_enabled()
        self.ctx.invalidate_addons()
        self.fill_backups()
        QMessageBox.information(self, "迁移结果", "\n".join(lines[:12]))

    # ---------- 公共 ----------
    def _sync_combos(self, *_args) -> None:
        versions = self.ctx.versions()
        for combo, placeholder in ((self.source_combo, None), (self.target_combo, None)):
            current = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            for version in versions:
                combo.addItem(f"Blender {version.version}", version.exe)
            index = combo.findData(current) if current else 0
            combo.setCurrentIndex(max(0, index))
            combo.blockSignals(False)
        current_restore = self.restore_version_combo.currentData()
        self.restore_version_combo.blockSignals(True)
        self.restore_version_combo.clear()
        for version in versions:
            self.restore_version_combo.addItem(f"Blender {version.version}", version.exe)
        index = self.restore_version_combo.findData(current_restore) if current_restore else 0
        self.restore_version_combo.setCurrentIndex(max(0, index))
        self.restore_version_combo.blockSignals(False)

        current_backup = self.restore_backup_combo.currentData()
        self.restore_backup_combo.blockSignals(True)
        self.restore_backup_combo.clear()
        for record in sorted(self.ctx.store.backups, key=lambda r: r.created_at, reverse=True):
            self.restore_backup_combo.addItem(
                f"{format_time(record.created_at)} · {record.addon_name} · {record.addon_version}", record)
        index = 0
        if current_backup is not None:
            for i in range(self.restore_backup_combo.count()):
                if self.restore_backup_combo.itemData(i).id == current_backup.id:
                    index = i
                    break
        self.restore_backup_combo.setCurrentIndex(index)
        self.restore_backup_combo.blockSignals(False)
        self.fill_picker()
        self.fill_backups()

    def on_show(self) -> None:
        # 版本与备份记录没有变化时跳过下拉框/整表重建，切页更快
        key = (tuple(version.exe.lower() for version in self.ctx.versions()),
               tuple(record.id for record in self.ctx.store.backups))
        if key == self._sync_key:
            return
        self._sync_key = key
        if not self._shown_once:
            # 首次进入先把页面画出来，再在事件循环空闲时加载数据，避免切页卡顿
            self._shown_once = True
            QTimer.singleShot(80, self._sync_combos)
            return
        self._sync_combos()

    def _run_progress(self, func, message: str) -> None:
        if self._worker and self._worker.isRunning():
            QMessageBox.information(self, "请稍候", "上一个操作还未完成。")
            return
        self._task_token = self.window.begin_task(message, 0, timeout=1800)
        self._worker = ProgressWorker(func)
        self._worker.progress.connect(self._on_progress)
        self._worker.done.connect(self._backup_done)
        self._worker.failed.connect(self._worker_failed)
        self._worker.start()

    def _on_progress(self, done: int, total: int, label: str) -> None:
        self.window.update_task(self._task_token, done=done, total=total, label=label)

    def hide_busy(self) -> None:
        token = getattr(self, "_task_token", None)
        self._task_token = None
        self.window.end_task(token)

    def _worker_failed(self, message: str, trace: str) -> None:
        token = getattr(self, "_task_token", None)
        self._task_token = None
        self.window.fail_task(token, f"操作失败：{message}")
        QMessageBox.critical(self, "操作失败", f"{message}\n\n{trace[-1200:]}")
