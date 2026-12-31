"""版本管理中的“偏好设置”窗口：查看快照、保存/恢复、读取偏好参数。"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QProgressBar, QPushButton,
                               QScrollArea, QSpinBox, QStackedWidget, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from app.context import AppContext
from app.core import live_bridge, prefs_backup, prefs_state, prefs_values
from app.models import BlenderVersion, format_time
from app.ui.message_box import QMessageBox
from app.ui.widgets import (QComboBox, SectionTitle, ThemedDialog, format_bytes, make_item, muted, open_path,
                            setup_table)
from app.workers.tasks import FunctionWorker, ProgressWorker


class PreferencesDialog(ThemedDialog):
    def __init__(self, ctx: AppContext, version: BlenderVersion, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.version = version
        self._worker: FunctionWorker | None = None
        self._env_worker: FunctionWorker | None = None
        self._dump_worker: ProgressWorker | None = None
        self._params_started = 0.0
        self._params_stage_text = ""
        self._records: list[dict] = []
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._tick_elapsed)
        self.setWindowTitle(f"偏好设置 · Blender {version.version}")
        self.resize(1060, 730)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 8, 22, 16)
        layout.setSpacing(10)
        header = QHBoxLayout()
        header.addWidget(SectionTitle(f"Blender {version.version} · 偏好设置与插件状态"))
        header.addStretch()
        self.include_addons_check = QCheckBox("同时保存插件文件")
        self.include_addons_check.setToolTip(
            "完整环境快照：额外保存本地插件文件、来源分类、目标路径和共享状态。\n"
            "共享插件只保存一次；官方在线扩展与内置插件不打包。")
        header.addWidget(self.include_addons_check)
        self.save_button = QPushButton("保存当前设置")
        self.save_button.clicked.connect(self.save_snapshot)
        self.open_button = QPushButton("打开保存目录")
        self.open_button.setObjectName("ghost")
        self.open_button.clicked.connect(self.open_snapshot_dir)
        close_button = QPushButton("关闭")
        close_button.setObjectName("ghost")
        close_button.clicked.connect(self.accept)
        header.addWidget(self.save_button)
        header.addWidget(self.open_button)
        header.addWidget(close_button)
        layout.addLayout(header)

        self.info = muted("")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self._scope = "core"
        self._param_level = "categories"
        self._build_snapshot_tab()
        self._build_params_tab()
        self.refresh()

    def _update_scope_summary(self) -> None:
        core_count = sum(1 for change in self._changes if change.get("scope") == "core")
        addon_count = sum(1 for change in self._changes if change.get("scope") == "addon")
        if self._diff:
            self.params_summary.setText(
                f"读取完成：Blender 偏好设置 {core_count} 项 · 插件状态设置 {addon_count} 项。")
        else:
            self.params_summary.setText("尚未读取。点击右上角「读取当前设置参数」开始读取。")

    def _open_scope(self, scope: str) -> None:
        if not self._diff:
            return
        if self._pending and scope != self._scope:
            QMessageBox.information(self, "未应用修改", "请先应用或撤销当前修改，再切换分类。")
            return
        self._scope = scope
        self._param_level = "detail"
        self.scope_title.setText("Blender 偏好设置" if scope == "core" else "插件状态设置")
        self.params_filter.setPlaceholderText(
            "按分类 / 参数名过滤…" if scope == "core" else "按插件名 / 参数名过滤…")
        self.params_filter.clear()
        self.filter_row.setVisible(True)
        self._render_cards()
        self.param_pages.setCurrentIndex(1)

    def _back_categories(self) -> None:
        if self._pending and QMessageBox.question(
                self, "未应用修改", "返回将丢弃未应用的修改，继续吗？") != QMessageBox.Yes:
            return
        self._pending.clear()
        self._param_level = "categories"
        self.filter_row.setVisible(False)
        self._render_categories()
        self.param_pages.setCurrentIndex(0)

    def _render_categories(self) -> None:
        while self.category_grid.count():
            item = self.category_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        core_count = sum(1 for c in self._changes if c.get("scope") == "core")
        addon_count = sum(1 for c in self._changes if c.get("scope") == "addon")
        for column, (scope, title, detail, count) in enumerate((
                ("core", "Blender 偏好设置", "仅显示相对出厂默认值的偏好修改", core_count),
                ("addon", "插件状态设置", "仅显示插件设置修改及插件状态", addon_count))):
            card = QPushButton(f"{title}\n\n{detail}\n\n{count} 项修改   进入 →")
            card.setObjectName("card")
            card.setCursor(Qt.PointingHandCursor)
            card.setMinimumHeight(180)
            card.setStyleSheet("text-align:left; padding:24px; font-size:12pt;")
            card.clicked.connect(lambda _=False, s=scope: self._open_scope(s))
            self.category_grid.addWidget(card, 0, column)


    # ---------- 快照页 ----------
    def _build_snapshot_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(8)
        layout.addWidget(muted(
            "设置快照包含完整的 userpref.blend（偏好设置 + 插件设置）和插件安装/启用清单。"
            "自动保存只在 Blender 由本软件启动、且退出前确实改过设置时创建；"
            "设置快照超过 30 天或超过设置中的保留数量会被自动清理，"
            "若某版本 30 天没有新的设置变化，最新设置快照会自动转为永久保存。"))
        self.table = QTableWidget(0, 7)
        self.table.setObjectName("snapshotTable")
        self.table.setHorizontalHeaderLabels(
            ["保存时间", "来源", "插件（安装 / 启用）", "修改项", "大小", "保留状态", "操作"])
        setup_table(self.table, row_height=44)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        for index in (0, 2, 3, 4, 5, 6):
            header.setSectionResizeMode(index, QHeaderView.Fixed)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.resizeSection(0, 150)
        header.resizeSection(2, 122)
        header.resizeSection(3, 64)
        header.resizeSection(4, 78)
        header.resizeSection(5, 96)
        header.resizeSection(6, 300)
        layout.addWidget(self.table, 1)
        bottom = QHBoxLayout()
        self.snapshot_note = muted("")
        self.snapshot_note.setWordWrap(True)
        bottom.addWidget(self.snapshot_note, 1)
        self.backup_button = QPushButton("去备份插件文件")
        self.backup_button.setObjectName("ghost")
        self.backup_button.setToolTip(
            "偏好设置快照只保存启用状态和设置，不包含插件文件本身；"
            "替换 Blender 安装目录前请先到“备份与迁移”备份插件文件")
        self.backup_button.clicked.connect(self.go_backup_page)
        bottom.addWidget(self.backup_button)
        layout.addLayout(bottom)
        self.tabs.addTab(tab, "保存历史")

    # ---------- 修改项页（卡片网格，可编辑 + 一键应用） ----------
    def _build_params_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(8)
        row = QHBoxLayout()
        hint = muted(
            "读取后先选择 Blender 偏好设置或插件状态设置，再查看相应修改项。"
            "可在二级页面编辑并一键应用；应用前会自动备份当前偏好。")
        hint.setWordWrap(True)
        self.params_hint = hint
        row.addWidget(hint, 1)
        self.read_button = QPushButton("读取当前设置参数")
        self.read_button.setToolTip("临时启动一次后台 Blender 导出偏好并与默认值对比；只读，不修改任何文件")
        self.read_button.clicked.connect(self.read_preferences)
        row.addWidget(self.read_button)
        layout.addLayout(row)

        self.params_progress = QProgressBar()
        self.params_progress.setRange(0, 100)
        self.params_progress.setValue(0)
        self.params_progress.setTextVisible(True)
        self.params_progress.setVisible(False)
        layout.addWidget(self.params_progress)
        self.params_stage = muted("")
        self.params_stage.setVisible(False)
        layout.addWidget(self.params_stage)

        # 过滤 + 摘要
        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("筛选"))
        self.params_filter = QLineEdit()
        self.params_filter.setPlaceholderText("按分类 / 插件名 / 参数名过滤…")
        self.params_filter.textChanged.connect(self._render_cards)
        self.filter_row = QWidget()
        self.filter_row.setLayout(filter_row)
        layout.addWidget(self.filter_row)
        self.params_summary = muted("尚未读取。点击右上角「读取当前设置参数」开始读取。")
        self.params_summary.setWordWrap(True)
        layout.addWidget(self.params_summary)

        # 分类入口与参数详情两级页面
        self.param_pages = QStackedWidget()
        category_page = QWidget()
        category_layout = QVBoxLayout(category_page)
        category_layout.setContentsMargins(0, 0, 0, 0)
        category_layout.setSpacing(8)
        self.category_grid = QGridLayout()
        self.category_grid.setContentsMargins(0, 0, 0, 0)
        self.category_grid.setSpacing(12)
        category_layout.addLayout(self.category_grid)
        category_layout.addStretch(1)
        self.param_pages.addWidget(category_page)

        detail_page = QWidget()
        detail_layout = QVBoxLayout(detail_page)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        detail_nav = QHBoxLayout()
        back = QPushButton("← 返回读取设置")
        back.setObjectName("ghost")
        back.clicked.connect(self._back_categories)
        detail_nav.addWidget(back)
        self.scope_title = QLabel("")
        self.scope_title.setStyleSheet("font-weight:600; font-size:11pt;")
        detail_nav.addWidget(self.scope_title)
        detail_nav.addStretch(1)
        detail_layout.addLayout(detail_nav)
        self.cards_scroll = QScrollArea()
        self.cards_scroll.setWidgetResizable(True)
        self.cards_scroll.setFrameShape(QFrame.NoFrame)
        self.cards_host = QWidget()
        self.cards_grid = QGridLayout(self.cards_host)
        self.cards_grid.setContentsMargins(0, 0, 0, 0)
        self.cards_grid.setSpacing(12)
        self.cards_scroll.setWidget(self.cards_host)
        detail_layout.addWidget(self.cards_scroll, 1)
        self.param_pages.addWidget(detail_page)
        layout.addWidget(self.param_pages, 1)

        # 底部操作栏
        action_row = QHBoxLayout()
        self.pending_label = muted("未应用修改 0 项")
        action_row.addWidget(self.pending_label)
        action_row.addStretch()
        self.revert_button = QPushButton("撤销未应用修改")
        self.revert_button.setObjectName("ghost")
        self.revert_button.clicked.connect(self._revert_pending)
        action_row.addWidget(self.revert_button)
        self.apply_button = QPushButton("一键应用")
        self.apply_button.setToolTip("把卡片里改过的值写回 Blender 偏好；会先自动备份当前偏好，需关闭该版本 Blender")
        self.apply_button.clicked.connect(self.apply_changes)
        action_row.addWidget(self.apply_button)
        layout.addLayout(action_row)

        self.params_note = muted("")
        self.params_note.setWordWrap(True)
        layout.addWidget(self.params_note)
        self.tabs.addTab(tab, "读取设置")

        self._changes: list[dict] = []
        self._editors: dict[str, tuple[dict, object]] = {}
        self._pending: dict[str, object] = {}
        self._apply_worker: ProgressWorker | None = None
        self._diff: dict = {}
        self._update_action_state()

    # ---------- 关闭保护 ----------
    def _worker_busy(self) -> bool:
        return bool((self._worker and self._worker.isRunning()) or
                    (self._env_worker and self._env_worker.isRunning()) or
                    (self._dump_worker and self._dump_worker.isRunning()) or
                    (self._apply_worker and self._apply_worker.isRunning()))

    def accept(self) -> None:
        # 读取/保存进行中直接关闭会让后台线程随窗口销毁，先等任务结束
        if self._worker_busy():
            QMessageBox.information(self, "请稍候", "当前操作尚未完成，请等待完成后再关闭。")
            return
        super().accept()

    def reject(self) -> None:
        if self._worker_busy():
            QMessageBox.information(self, "请稍候", "当前操作尚未完成，请等待完成后再关闭。")
            return
        super().reject()

    # ---------- 数据刷新 ----------
    def refresh(self) -> None:
        prefs = prefs_state.prefs_file(self.version)
        lines = []
        if prefs is None:
            lines.append("偏好文件：尚未生成。请先启动一次该版本 Blender，并在偏好设置中保存。")
        else:
            try:
                stat = prefs.stat()
                lines.append(f"偏好文件：{prefs}")
                lines.append(f"最后修改：{format_time(stat.st_mtime)} · 大小：{format_bytes(stat.st_size)}")
            except Exception:
                lines.append(f"偏好文件：{prefs}（无法读取大小）")
        lines.append(f"设置快照目录：{prefs_backup.snapshot_root(self.ctx.store)}")
        lines.append("提示：默认用户插件目录（%APPDATA%\\Blender Foundation\\…）不会因替换 Blender 程序被删除；"
                     "但位于 Blender 安装目录或便携模式目录内的插件会随目录一起丢失。")
        self.info.setText("\n".join(lines))
        self.save_button.setEnabled(prefs is not None)
        self.fill_snapshots()

    def fill_snapshots(self) -> None:
        records = prefs_backup.list_snapshots(self.ctx.store, self.version.exe)
        self._records = records
        addons = (records[0].get("addons") or []) if records else []
        self.table.setRowCount(len(records))
        for row, record in enumerate(records):
            self.table.setRowHeight(row, 44)
            self.table.setItem(row, 0, make_item(
                format_time(float(record.get("created_at", 0) or 0))))
            self.table.setItem(row, 1, make_item(str(record.get("reason") or "手动保存"),
                                                 tooltip=str(record.get("archive_path", ""))))
            enabled_text = (str(record.get("enabled_count", 0))
                            if record.get("enabled_known", True) else "未知")
            count_tip = f"安装 {record.get('installed_count', 0)} 个，启用 {enabled_text} 个"
            risk_count = int(record.get("risk_count", 0) or 0)
            if risk_count:
                names = "、".join(str(x) for x in (record.get("risk_addons") or [])[:8])
                count_tip += (f"\n\n需要备份（位于安装目录内的第三方插件）：{risk_count} 个\n{names}")
            online_count = int(record.get("online_count", 0) or 0)
            if online_count:
                names = "、".join(
                    str(item.get("name", ""))
                    for item in (record.get("online_items") or [])[:8])
                count_tip += f"\n\n官方在线扩展（无需备份）：{online_count} 个\n{names}"
            self.table.setItem(row, 2, make_item(
                f"{record.get('installed_count', 0)} / {enabled_text}",
                tooltip=count_tip, align=Qt.AlignCenter))
            # 修改项数：旧快照/未做差异分析的显示「未记录」，不误显示为 0
            diff_status = str(record.get("diff_status", "") or "")
            if diff_status == "not_collected" or "change_count" not in record:
                diff_text = "未记录"
                diff_tip = "该设置快照未记录差异。可在「修改项」页读取当前与出厂默认的不同。"
            else:
                diff_text = str(record.get("change_count", 0))
                diff_tip = f"与出厂默认不同的设置共 {diff_text} 项"
            self.table.setItem(row, 3, make_item(diff_text, tooltip=diff_tip,
                                                 align=Qt.AlignCenter))
            self.table.setItem(row, 4, make_item(
                format_bytes(int(record.get("size_bytes", 0) or 0)), align=Qt.AlignCenter))
            permanent = bool(record.get("permanent"))
            state = make_item("永久保留" if permanent else "自动清理",
                              "#3ecf8e" if permanent else "#f2c14e",
                              tooltip=str(record.get("note") or ""))
            self.table.setItem(row, 5, state)
            self.table.setCellWidget(row, 6, self._row_actions(record))
        if records:
            permanent = sum(1 for item in records if item.get("permanent"))
            risky = [item for item in records if int(item.get("risk_count", 0) or 0)]
            text = (f"共 {len(records)} 份设置快照，其中永久保留 {permanent} 份。"
                    "恢复前请先关闭该版本 Blender，恢复会自动备份当前偏好。")
            if risky:
                text += ("\n注意：有设置快照记录到插件文件位于 Blender 安装目录内。"
                         "偏好设置快照不包含插件文件本身，替换 Blender 前请先用下方按钮备份插件文件。")
            self.snapshot_note.setText(text)
        else:
            self.snapshot_note.setText(
                "还没有设置快照。点击“保存当前设置”，或通过管家启动一次 Blender 并修改设置后自动生成。")

    def _row_actions(self, record: dict) -> QWidget:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(5)
        preview = QPushButton("查看")
        preview.setObjectName("ghost")
        preview.setToolTip("预览这份设置快照保存了哪些设置，并可选择要恢复的参数")
        preview.clicked.connect(lambda _=False, r=record: self.show_snapshot_preview(r))
        restore = QPushButton("恢复")
        restore.clicked.connect(lambda _=False, r=record: self.restore_snapshot(r))
        env_restore = None
        if record.get("env_included"):
            env_restore = QPushButton("恢复插件文件")
            env_restore.setToolTip(
                f"这份快照包含 {record.get('env_addon_count', 0)} 个插件文件；"
                "恢复前会先比较差异，并在覆盖前自动备份")
            env_restore.clicked.connect(
                lambda _=False, r=record: self.restore_environment_snapshot(r))
        pin = QPushButton("取消固定" if record.get("permanent") else "固定")
        pin.setObjectName("ghost")
        pin.clicked.connect(lambda _=False, r=record: self.toggle_permanent(r))
        delete = QPushButton("删除")
        delete.setObjectName("ghost")
        delete.clicked.connect(lambda _=False, r=record: self.delete_snapshot(r))
        for button in (preview, restore, env_restore, pin, delete):
            if button is not None:
                row.addWidget(button)
        return box

    def show_snapshot_preview(self, record: dict) -> None:
        dialog = SnapshotPreviewDialog(self.ctx, self.version, record, self)
        dialog.restored.connect(self._on_snapshot_items_restored)
        dialog.exec()
        self.fill_snapshots()

    def _on_snapshot_items_restored(self, message: str) -> None:
        self.snapshot_note.setText(message)
        self.ctx.statusMessage.emit(message)

    # ---------- 操作 ----------
    def _set_busy(self, busy: bool, message: str = "") -> None:
        self.save_button.setEnabled(not busy and prefs_state.prefs_file(self.version) is not None)
        self.read_button.setEnabled(not busy)
        self._update_action_state()
        if message:
            self.snapshot_note.setText(message)

    def save_snapshot(self) -> None:
        if self._worker and self._worker.isRunning():
            QMessageBox.information(self, "请稍候", "上一次操作还没有完成。")
            return
        keep = int(self.ctx.store.settings.get("prefs_keep_count", prefs_backup.DEFAULT_KEEP) or 0)
        extra_dirs = list(self.ctx.extra_dirs())
        include_addons = self.include_addons_check.isChecked()
        self._set_busy(True, "正在扫描插件并保存设置快照…"
                            + ("（含插件文件，文件较多时需要更久）" if include_addons else ""))
        self._worker = FunctionWorker(self._save_job, keep, extra_dirs, include_addons)
        self._worker.done.connect(self._save_done)
        self._worker.failed.connect(self._save_failed)
        self._worker.start()

    def _save_job(self, keep: int, extra_dirs: list[str], include_addons: bool = False):
        # 若已读取过修改项，把差异一并写进快照（完整 userpref.blend 仍始终保留）
        diff = self._diff if self._diff.get("changes") else None
        record = prefs_backup.create_snapshot(
            self.ctx.store, self.version, reason="手动保存（版本管理）", extra_dirs=extra_dirs,
            preference_diff=diff, include_addons=include_addons, shared_dirs=extra_dirs)
        retention = prefs_backup.apply_retention(self.ctx.store, keep)
        return record, retention

    def _save_done(self, result) -> None:
        self._set_busy(False)
        self.refresh()
        record, retention = result
        enabled_text = (record.get("enabled_count", 0)
                        if record.get("enabled_known", True) else "未知（偏好文件不可解析）")
        message = (f"已保存 Blender {self.version.version} 的偏好与插件状态的设置快照。\n\n"
                   f"安装插件：{record.get('installed_count', 0)} 个\n"
                   f"启用插件：{enabled_text}\n"
                   f"设置快照文件：{record.get('archive_path', '')}")
        if record.get("env_included"):
            message += (f"\n完整环境：已保存 {record.get('env_addon_count', 0)} 个插件、"
                        f"{record.get('env_file_count', 0)} 个文件")
        if retention.get("deleted"):
            message += f"\n已按保留策略清理旧设置快照 {retention['deleted']} 份。"
        risk_count = int(record.get("risk_count", 0) or 0)
        if risk_count:
            names = "、".join(str(x) for x in (record.get("risk_addons") or [])[:8])
            message += (f"\n\n注意：{risk_count} 个第三方插件位于 Blender 安装目录内，"
                        f"替换或删除该安装目录时会一起丢失，需要备份：\n{names}")
        online_count = int(record.get("online_count", 0) or 0)
        if online_count:
            names = "、".join(
                str(item.get("name", "")) for item in (record.get("online_items") or [])[:8])
            message += (f"\n\n另有 {online_count} 个 Blender 官方在线扩展无需备份文件，"
                        f"恢复设置快照后可在 Blender 的“获取扩展”中搜索安装：\n{names}")
        QMessageBox.information(self, "保存完成", message)
        self.ctx.statusMessage.emit(f"已保存偏好设置快照：Blender {self.version.version}")

    def _save_failed(self, message: str, trace: str) -> None:
        self._set_busy(False)
        QMessageBox.critical(self, "保存失败", f"{message}\n\n{trace[-1000:]}")

    def restore_snapshot(self, record: dict) -> None:
        if live_bridge.is_running(self.version):
            QMessageBox.warning(self, "无法恢复",
                                "该版本 Blender 正在运行，请先关闭 Blender 再恢复偏好设置。")
            return
        risk_count = int(record.get("risk_count", 0) or 0)
        risk_text = ""
        if risk_count:
            names = "、".join(str(x) for x in (record.get("risk_addons") or [])[:8])
            risk_text = (f"\n\n需要备份的第三方插件（位于安装目录内）：{names}\n"
                         "如果这些文件已随旧版本删除，恢复后仍需从备份包恢复或重新安装。")
        online_count = int(record.get("online_count", 0) or 0)
        if online_count:
            names = "、".join(
                str(item.get("name", "")) for item in (record.get("online_items") or [])[:8])
            risk_text += (f"\n\n官方在线扩展（无需备份）：{names}\n"
                          "恢复后可在 Blender 的“获取扩展”中搜索名称重新安装。")
        if QMessageBox.question(
            self, "恢复偏好设置",
            f"将用 {format_time(float(record.get('created_at', 0) or 0))} 的设置快照覆盖当前偏好设置。\n\n"
            "恢复前会自动把当前 userpref.blend 备份到设置快照目录。\n"
            "插件文件本身不会被恢复，只恢复偏好与插件设置。"
            f"{risk_text}\n\n继续吗？"
        ) != QMessageBox.Yes:
            return
        ok, message = prefs_backup.restore_snapshot(self.ctx.store, record, self.version)
        if ok:
            self.ctx.invalidate_enabled(self.version.exe)
            self.ctx.statusMessage.emit("已恢复偏好设置，重启 Blender 后生效")
            QMessageBox.information(self, "恢复完成", message)
        else:
            QMessageBox.warning(self, "恢复失败", message)

    def restore_environment_snapshot(self, record: dict) -> None:
        """恢复快照中的插件文件：先比较差异，覆盖前自动备份，共享插件受保护。"""
        if live_bridge.is_running(self.version):
            QMessageBox.warning(self, "无法恢复",
                                "该版本 Blender 正在运行，请先关闭 Blender 再恢复插件文件。")
            return
        if self._env_worker is not None and self._env_worker.isRunning():
            QMessageBox.information(self, "请稍候", "上一次插件文件恢复还没有完成。")
            return
        count = int(record.get("env_addon_count", 0) or 0)
        if QMessageBox.question(
            self, "恢复插件文件",
            f"将比较并恢复这份设置快照中的 {count} 个插件文件。\n\n"
            "只写入有差异的插件；覆盖/删除前会自动备份；"
            "正被其它 Blender 版本使用的共享插件会跳过。\n\n继续吗？"
        ) != QMessageBox.Yes:
            return
        backup_dir = self.ctx.store.settings.get("backup_dir", "")
        self.snapshot_note.setText("正在比较并恢复插件文件…")
        self._env_worker = FunctionWorker(
            prefs_backup.restore_environment, self.ctx.store, record, self.version,
            backup_dir, self.ctx.store.add_backup)
        self._env_worker.done.connect(self._env_restore_done)
        self._env_worker.failed.connect(self._env_restore_failed)
        self._env_worker.start()

    def _env_restore_done(self, result: dict) -> None:
        message = str((result or {}).get("message") or "")
        self.snapshot_note.setText(message)
        self.ctx.statusMessage.emit(message)
        self.ctx.invalidate_addons(self.version.exe)
        self.ctx.invalidate_enabled(self.version.exe)
        self.fill_snapshots()
        if (result or {}).get("ok"):
            QMessageBox.information(self, "插件文件恢复完成", message)
        else:
            QMessageBox.warning(self, "插件文件恢复结果", message)

    def _env_restore_failed(self, message: str, trace: str) -> None:
        self.snapshot_note.setText(f"插件文件恢复失败：{message}")
        QMessageBox.critical(self, "插件文件恢复失败", f"{message}\n\n{trace[-1000:]}")

    def toggle_permanent(self, record: dict) -> None:
        value = not bool(record.get("permanent"))
        if prefs_backup.set_permanent(self.ctx.store, str(record.get("id")), value):
            self.fill_snapshots()
            self.ctx.statusMessage.emit("已固定设置快照，不会被自动清理" if value else "已取消固定")

    def delete_snapshot(self, record: dict) -> None:
        if QMessageBox.question(
            self, "删除设置快照",
            "确定删除这份设置快照吗？删除后无法恢复。\n\n"
            f"{record.get('archive_path', '')}"
        ) != QMessageBox.Yes:
            return
        if prefs_backup.delete_snapshot(self.ctx.store, str(record.get("id"))):
            self.fill_snapshots()
            self.ctx.statusMessage.emit("已删除设置快照")

    def open_snapshot_dir(self) -> None:
        root = prefs_backup.snapshot_root(self.ctx.store)
        root.mkdir(parents=True, exist_ok=True)
        open_path(str(root))

    def go_backup_page(self) -> None:
        """把快照里需要备份的本地插件带到“备份与迁移”，并同步左侧菜单高亮。"""
        records = prefs_backup.list_snapshots(self.ctx.store, self.version.exe)
        record = records[0] if records else {}
        modules = [str(item.get("module", ""))
                   for item in (record.get("risk_items") or [])
                   if item.get("module")]
        online = record.get("online_items") or []
        host = self.parent()
        window = getattr(host, "window", None)
        if window is None or not hasattr(window, "switch_page"):
            window = host if hasattr(host, "switch_page") else None
        self.accept()
        if window is not None:
            # 备份页按“当前版本”操作，先切到这份快照对应的版本，避免勾选不到插件
            self.ctx.set_current_version(self.version.exe)
            if hasattr(window, "sync_version_combo"):
                window.sync_version_combo()
            window.switch_page(5)
            page = window.pages[5]
            if hasattr(page, "prepare_backup"):
                page.prepare_backup(modules, online)
            if online:
                self.ctx.statusMessage.emit(
                    "在线扩展无需备份，恢复设置快照后可在 Blender 的“获取扩展”中搜索安装")

    # ---------- 偏好参数 ----------
    def read_preferences(self) -> None:
        exe = Path(self.version.exe)
        if not exe.exists():
            QMessageBox.warning(self, "无法读取", f"Blender 可执行文件不存在：\n{exe}")
            return
        if live_bridge.is_running(self.version):
            QMessageBox.warning(
                self, "请先关闭 Blender",
                "该版本 Blender 正在运行。读取设置参数会临时启动一个后台 Blender，"
                "请先关闭当前 Blender 再读取，避免偏好文件被同时写入。")
            return
        if QMessageBox.question(
            self, "读取设置参数",
            "将临时启动一次后台 Blender 来导出设置参数与插件设置。\n\n"
            "· 会加载已启用插件，插件多时可能需要一两分钟；\n"
            "· 只读导出，不修改任何文件或偏好；\n"
            "· 读取期间请不要关闭管理器的这次任务。\n\n继续吗？"
        ) != QMessageBox.Yes:
            return
        if (self._worker and self._worker.isRunning()) or (
                self._dump_worker and self._dump_worker.isRunning()):
            QMessageBox.information(self, "请稍候", "上一次操作还没有完成。")
            return
        self._set_busy(True)
        self.params_note.setText("正在后台读取设置参数，插件较多时可能需要一两分钟…")
        self._params_started = time.time()
        self._params_stage_text = "正在启动后台 Blender（加载已启用插件）"
        self.params_progress.setRange(0, 0)
        self.params_progress.setVisible(True)
        self.params_stage.setText("已用时 0 秒 · " + self._params_stage_text)
        self.params_stage.setVisible(True)
        self._elapsed_timer.start()
        timeout = max(90.0, float(self.ctx.store.settings.get("test_timeout", 120) or 120))
        env = {}
        if getattr(self.version, "scripts_dir", ""):
            env["BLENDER_USER_SCRIPTS"] = str(self.version.scripts_dir)
        self._dump_worker = ProgressWorker(
            lambda report: prefs_values.read_changes(
                str(exe), timeout,
                lambda percent, label: report(percent, 100, label), env=env))
        self._dump_worker.progress.connect(self._on_dump_progress)
        self._dump_worker.done.connect(self._params_done)
        self._dump_worker.failed.connect(self._params_failed)
        self._dump_worker.start()

    def _tick_elapsed(self) -> None:
        if not self._params_started:
            return
        elapsed = int(time.time() - self._params_started)
        self.params_stage.setText(f"已用时 {elapsed} 秒 · {self._params_stage_text}")

    def _on_dump_progress(self, done: int, total: int, label: str) -> None:
        if self.params_progress.maximum() == 0:
            self.params_progress.setRange(0, 100)
        self.params_progress.setValue(max(0, min(100, int(done))))
        self._params_stage_text = label or "正在读取设置参数"
        self._tick_elapsed()

    def _stop_progress(self) -> None:
        self._elapsed_timer.stop()
        self._params_started = 0.0
        self.params_progress.setVisible(False)
        self.params_stage.setVisible(False)

    def _params_done(self, diff: dict) -> None:
        self._stop_progress()
        self._set_busy(False)
        self._diff = diff
        self._changes = list(diff.get("changes", []))
        self._pending.clear()
        self._update_scope_summary()
        self._param_level = "categories"
        self.filter_row.setVisible(False)
        self._render_categories()
        self.param_pages.setCurrentIndex(0)
        self.params_note.setText("")
        self._update_action_state()

    def _params_failed(self, message: str, trace: str) -> None:
        self._stop_progress()
        self._set_busy(False)
        self.params_note.setText(f"读取失败：{message}")
        QMessageBox.critical(self, "读取失败", f"{message}\n\n{trace[-1000:]}")

    # ---------- 卡片渲染 ----------
    def _render_cards(self) -> None:
        # 清空旧卡片
        while self.cards_grid.count():
            item = self.cards_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._editors.clear()

        keyword = (self.params_filter.text() or "").strip().lower()
        groups: dict[str, list[dict]] = {}
        order: list[str] = []
        for change in self._changes:
            if change.get("scope") != self._scope:
                continue
            label = change["category"] if change["scope"] == "core" else f"插件 · {change.get('addon_name') or change['module']}"
            if keyword:
                hay = (f"{label} {change['property']} {change.get('title','')} "
                       f"{prefs_values.property_label(change)}").lower()
                if keyword not in hay:
                    continue
            if label not in groups:
                groups[label] = []
                order.append(label)
            groups[label].append(change)

        columns = 2
        for index, label in enumerate(order):
            card = self._make_card(label, groups[label])
            self.cards_grid.addWidget(card, index // columns, index % columns)
        self.cards_grid.setRowStretch(len(order) // columns + 1, 1)
        self._update_action_state()

    def _make_card(self, title: str, changes: list[dict]) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        head = QLabel(f"{title}（{len(changes)} 项）")
        head.setStyleSheet("font-size:11.5pt; font-weight:650; background:transparent;")
        lay.addWidget(head)
        for change in changes:
            lay.addWidget(self._change_row(change))
        lay.addStretch(1)
        return card

    def _change_row(self, change: dict) -> QWidget:
        key = change["key"]
        box = QFrame()
        box.setStyleSheet("QFrame { background:rgba(255,255,255,0.03); border-radius:8px; }")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(4)

        top = QHBoxLayout()
        display_name = prefs_values.property_label(change)
        name = QLabel(display_name)
        name.setToolTip(f"英文标识：{change['property']}")
        name.setStyleSheet("font-weight:600; background:transparent;")
        top.addWidget(name, 1)
        default_text = self._format_value(change.get("default"))
        top.addWidget(muted(f"默认：{default_text}"))
        lay.addLayout(top)

        bottom = QHBoxLayout()
        container, value_widget = self._make_value_widget(change)
        bottom.addWidget(container, 1)
        reset = QPushButton("恢复默认")
        reset.setObjectName("ghost")
        reset.setToolTip("把此项设为出厂默认值，随「一键应用」一起写回")
        reset.clicked.connect(lambda _=False, k=key: self._reset_one(k))
        if not change.get("writable"):
            reset.setEnabled(False)
        bottom.addWidget(reset)
        lay.addLayout(bottom)
        self._editors[key] = (change, value_widget)
        return box

    def _make_value_widget(self, change: dict) -> tuple[QWidget, QWidget]:
        """返回 (显示容器, 取值控件)。"""
        editor = change["editor"]
        current = change.get("current")
        writable = change.get("writable", False)
        if editor == "bool":
            widget = QCheckBox("启用" if current else "未启用")
            widget.setChecked(bool(current))
            widget.toggled.connect(lambda _=False, k=change["key"]: self._on_edited(k))
            widget.toggled.connect(lambda on, w=widget: w.setText("启用" if on else "未启用"))
            widget.setEnabled(writable)
            return widget, widget
        if editor == "int":
            widget = QSpinBox()
            cons = change.get("constraints", {})
            widget.setRange(int(cons.get("hard_min", -2147483648)),
                            int(cons.get("hard_max", 2147483647)))
            widget.setValue(int(current or 0))
            widget.valueChanged.connect(lambda _=0, k=change["key"]: self._on_edited(k))
            widget.setEnabled(writable)
            return widget, widget
        if editor == "float":
            widget = QDoubleSpinBox()
            cons = change.get("constraints", {})
            widget.setDecimals(4)
            widget.setRange(float(cons.get("hard_min", -1e12)),
                            float(cons.get("hard_max", 1e12)))
            widget.setValue(float(current or 0))
            widget.valueChanged.connect(lambda _=0.0, k=change["key"]: self._on_edited(k))
            widget.setEnabled(writable)
            return widget, widget
        if editor == "enum":
            widget = QComboBox()
            for entry in change.get("constraints", {}).get("enum_items", []):
                widget.addItem(entry.get("name") or entry.get("id"), entry.get("id"))
            idx = widget.findData(current)
            widget.setCurrentIndex(max(0, idx))
            widget.currentIndexChanged.connect(lambda _=0, k=change["key"]: self._on_edited(k))
            widget.setEnabled(writable)
            return widget, widget
        # string / path / password / unsupported
        widget = QLineEdit("" if current is None else str(current))
        if editor == "password":
            widget.setEchoMode(QLineEdit.Password)
        if editor == "path":
            container = QWidget()
            row = QHBoxLayout(container)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(4)
            row.addWidget(widget, 1)
            browse = QPushButton("…")
            browse.setObjectName("ghost")
            browse.setFixedWidth(30)
            browse.clicked.connect(lambda _=False, w=widget, c=change: self._browse_path(w, c))
            row.addWidget(browse)
            widget.textChanged.connect(lambda _="", k=change["key"]: self._on_edited(k))
            widget.setEnabled(writable)
            browse.setEnabled(writable)
            return container, widget
        widget.textChanged.connect(lambda _="", k=change["key"]: self._on_edited(k))
        widget.setReadOnly(not writable)
        return widget, widget

    def _browse_path(self, widget: QLineEdit, change: dict) -> None:
        if (change.get("subtype") or "") == "FILE_PATH":
            path = QFileDialog.getOpenFileName(self, "选择文件", widget.text())[0]
        else:
            path = QFileDialog.getExistingDirectory(self, "选择目录", widget.text())
        if path:
            widget.setText(path)

    # ---------- 值读写 ----------
    def _editor_value(self, change: dict, widget: QWidget):
        editor = change["editor"]
        if editor == "bool":
            return widget.isChecked()
        if editor == "int":
            return widget.value()
        if editor == "float":
            return widget.value()
        if editor == "enum":
            return widget.currentData()
        return widget.text()

    def _set_editor_value(self, change: dict, widget: QWidget, value) -> None:
        widget.blockSignals(True)
        editor = change["editor"]
        if editor == "bool":
            widget.setChecked(bool(value))
            widget.setText("启用" if value else "未启用")
        elif editor in ("int", "float"):
            widget.setValue(value if value is not None else 0)
        elif editor == "enum":
            widget.setCurrentIndex(max(0, widget.findData(value)))
        else:
            widget.setText("" if value is None else str(value))
        widget.blockSignals(False)

    @staticmethod
    def _format_value(value) -> str:
        if isinstance(value, bool):
            return "是" if value else "否"
        if isinstance(value, (list, tuple)):
            return "、".join(str(item) for item in value)
        if value is None or value == "":
            return "（空）"
        return str(value)

    # ---------- 未应用修改管理 ----------
    def _on_edited(self, key: str) -> None:
        entry = self._editors.get(key)
        if not entry:
            return
        change, widget = entry
        value = self._editor_value(change, widget)
        current = change.get("current")
        if self._same(value, current, change):
            self._pending.pop(key, None)
        else:
            self._pending[key] = value
        self._update_action_state()

    @staticmethod
    def _same(a, b, change: dict) -> bool:
        ptype = change.get("value_type")
        try:
            if ptype == "BOOLEAN":
                return bool(a) == bool(b)
            if ptype == "INT":
                return int(a) == int(b)
            if ptype == "FLOAT":
                return float(a) == float(b)
        except (TypeError, ValueError):
            pass
        return a == b

    def _reset_one(self, key: str) -> None:
        entry = self._editors.get(key)
        if not entry:
            return
        change, widget = entry
        self._set_editor_value(change, widget, change.get("default"))
        self._on_edited(key)

    def _revert_pending(self) -> None:
        for key in list(self._pending):
            entry = self._editors.get(key)
            if entry:
                change, widget = entry
                self._set_editor_value(change, widget, change.get("current"))
        self._pending.clear()
        self._update_action_state()

    def _update_action_state(self) -> None:
        count = len(self._pending)
        self.pending_label.setText(f"未应用修改 {count} 项")
        busy = self._worker_busy()
        detail = getattr(self, "_param_level", "categories") == "detail"
        self.apply_button.setVisible(detail)
        self.revert_button.setVisible(detail)
        self.pending_label.setVisible(detail)
        self.params_note.setVisible(detail)
        self.apply_button.setEnabled(count > 0 and not busy)
        self.revert_button.setEnabled(count > 0 and not busy)

    # ---------- 一键应用（写回偏好） ----------
    def apply_changes(self) -> None:
        if not self._pending:
            return
        if live_bridge.is_running(self.version):
            QMessageBox.warning(self, "请先关闭 Blender",
                                "该版本 Blender 正在运行。写回偏好前请先关闭它。")
            return
        # 汇总将修改的分类/插件
        scopes = {}
        changes_by_key = {change["key"]: change for change in self._changes}
        for key in self._pending:
            change = changes_by_key[key]
            label = change["category"] if change["scope"] == "core" else f"插件 · {change.get('addon_name') or change['module']}"
            scopes[label] = scopes.get(label, 0) + 1
        detail = "\n".join(f"· {label}：{n} 项" for label, n in scopes.items())
        box = QMessageBox(self)
        box.setWindowTitle("确认写回偏好")
        box.setText(f"将把以下 {len(self._pending)} 项修改写回 Blender {self.version.version}：\n\n{detail}\n\n"
                    "写回前会自动备份当前 userpref.blend。此操作会修改真实偏好文件。")
        box.setStandardButtons(QMessageBox.Cancel | QMessageBox.Ok)
        box.setDefaultButton(QMessageBox.Cancel)
        box.button(QMessageBox.Ok).setText("确认应用")
        box.button(QMessageBox.Cancel).setText("取消")
        if box.exec() != QMessageBox.Ok:
            return

        backup_path, error = prefs_backup.backup_current_prefs(self.ctx.store, self.version)
        if error:
            QMessageBox.critical(self, "已中止", f"{error}\n为避免风险，未做任何修改。")
            return

        items = []
        for key, desired in self._pending.items():
            change = changes_by_key[key]
            items.append({
                "key": key, "scope": change["scope"], "target": change.get("target", ""),
                "module": change.get("module", ""), "property": change["property"],
                "value_type": change.get("value_type", ""),
                "is_array": bool(change.get("is_array")),
                "expected_current": change.get("current"),
                "desired": desired,
            })
        self._set_busy(True)
        self.params_note.setText("正在写回偏好（已自动备份当前设置）…")
        self.params_progress.setRange(0, 0)
        self.params_progress.setVisible(True)
        exe = str(Path(self.version.exe))
        timeout = max(90.0, float(self.ctx.store.settings.get("test_timeout", 120) or 120))
        self._apply_worker = ProgressWorker(
            lambda report: prefs_values.apply_preferences(
                exe, items, timeout,
                lambda percent, label: report(percent, 100, label)))
        self._apply_worker.progress.connect(self._on_dump_progress)
        self._apply_worker.done.connect(self._apply_done)
        self._apply_worker.failed.connect(self._apply_failed)
        self._apply_worker.start()

    def _apply_done(self, data: dict) -> None:
        self._stop_progress()
        self._set_busy(False)
        results = {str(r.get("key")): r for r in (data.get("results") or [])}
        saved = bool(data.get("saved"))
        failed = [k for k, r in results.items() if not r.get("ok")]
        if saved and not failed:
            # 全部成功：更新内存模型，已恢复默认的项从修改清单移除
            changes_by_key = {change["key"]: change for change in self._changes}
            for key, desired in list(self._pending.items()):
                changes_by_key[key]["current"] = desired
            self._changes = [c for c in self._changes
                             if not self._same(c.get("current"), c.get("default"), c)]
            self._pending.clear()
            self._render_cards()
            self._update_scope_summary()
            self._render_categories()
            self.params_note.setText("修改已写入 userpref.blend，重启 Blender 后生效。")
            self.ctx.statusMessage.emit("偏好设置已写回并保存")
        else:
            lines = []
            for key, r in results.items():
                if not r.get("ok"):
                    lines.append(f"· {key}：{r.get('message','失败')}")
            if saved and failed:
                head = "部分项目写回失败。"
            elif not saved and not failed:
                head = "写回被中止：校验未通过（偏好可能已在别处被修改），未保存任何修改。"
            else:
                head = "写回失败，未保存。"
            QMessageBox.warning(self, "写回结果", head + ("\n\n" + "\n".join(lines[:20]) if lines else ""))
            self.params_note.setText(head + " 请重新读取后再试。")
        self._update_action_state()

    def _apply_failed(self, message: str, trace: str) -> None:
        self._stop_progress()
        self._set_busy(False)
        self.params_note.setText(f"写回失败：{message}")
        QMessageBox.critical(self, "写回失败", f"{message}\n\n{trace[-1000:]}")
        self._update_action_state()


class SnapshotPreviewDialog(ThemedDialog):
    """快照内容预览：查看保存了哪些设置，并可勾选要恢复的参数。"""

    restored = Signal(str)

    def __init__(self, ctx: AppContext, version: BlenderVersion, record: dict, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.version = version
        self.record = record
        self._worker: ProgressWorker | None = None
        self._changes: list[dict] = []
        self._pending_count = 0
        created = float(record.get("created_at", 0) or 0)
        self.setWindowTitle(f"设置快照内容 · {format_time(created)}")
        self.resize(900, 620)

        status, changes, manifest = prefs_backup.load_snapshot_changes(record)
        self._changes = changes
        names = {}
        for item in manifest.get("addons") or []:
            if isinstance(item, dict) and item.get("module"):
                names[str(item["module"])] = str(item.get("name") or "")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 8, 22, 16)
        layout.setSpacing(10)

        reason = str(record.get("reason") or "手动保存")
        summary = (f"保存时间 {format_time(created)} · 来源 {reason} · "
                   f"插件 {record.get('installed_count', 0)} 个 / "
                   f"启用 {'未知' if not record.get('enabled_known', True) else record.get('enabled_count', 0)} 个 · "
                   f"设置项 {len(changes)} 项")
        note = muted(summary)
        note.setWordWrap(True)
        layout.addWidget(note)

        self._names = names
        self._checked: dict[str, bool] = {}
        self._groups: dict[str, list[dict]] = {}
        self._group_order: list[str] = []
        self._scope_of: dict[str, str] = {}
        for change in changes:
            key = self._change_key(change)
            self._checked[key] = True
            label = self._scope_label(change, names)
            if label not in self._groups:
                self._groups[label] = []
                self._group_order.append(label)
                self._scope_of[label] = str(change.get("scope") or "addon")
            self._groups[label].append(change)
        self._current_group = ""

        if changes:
            self.pages = QStackedWidget()
            self.pages.addWidget(self._build_overview_page())
            self.pages.addWidget(self._build_detail_page())
            layout.addWidget(self.pages, 1)
        else:
            self.pages = None
            if status == "missing":
                message = "设置快照文件不存在或已损坏，无法查看内容或恢复。"
            else:
                message = ("这份设置快照没有记录设置清单（旧版本保存），只能使用“恢复整份设置快照”。"
                           "之后由管家保存的新设置快照都会带完整清单。")
            empty = muted(message)
            empty.setWordWrap(True)
            layout.addWidget(empty, 1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        layout.addWidget(self.progress)
        self.status_note = muted("")
        self.status_note.setWordWrap(True)
        layout.addWidget(self.status_note)

        bottom = QHBoxLayout()
        bottom.addStretch()
        self.restore_items = QPushButton("恢复选中项")
        self.restore_items.setEnabled(bool(changes))
        self.restore_items.clicked.connect(self._restore_selected)
        bottom.addWidget(self.restore_items)
        self.restore_all = QPushButton("恢复整份设置快照")
        self.restore_all.setObjectName("ghost")
        self.restore_all.clicked.connect(self._restore_full)
        bottom.addWidget(self.restore_all)
        layout.addLayout(bottom)
        self._update_footer()

    # ---------- 工具 ----------
    @staticmethod
    def _value_text(value) -> str:
        if value is None:
            return "—"
        if isinstance(value, bool):
            return "启用" if value else "未启用"
        if isinstance(value, float):
            return f"{value:g}"
        if isinstance(value, (list, tuple)):
            return "(" + ", ".join(SnapshotPreviewDialog._value_text(v) for v in value) + ")"
        return str(value)

    @staticmethod
    def _scope_label(change: dict, names: dict) -> str:
        if change.get("scope") == "core":
            return str(change.get("category") or "界面偏好")
        module = str(change.get("module") or "")
        name = str(change.get("addon_name") or names.get(module) or module)
        return f"插件 · {name}"

    # ---------- 卡片页面 ----------
    @staticmethod
    def _change_key(change: dict) -> str:
        return str(change.get("key") or f"{change.get('module','')}:{change.get('property','')}")

    def _build_overview_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        tools = QHBoxLayout()
        tools.addWidget(muted("按分类或插件查看这份设置快照保存了哪些参数。"))
        tools.addStretch()
        select_all = QPushButton("全选")
        select_all.setObjectName("ghost")
        select_all.clicked.connect(lambda: self._check_all(True))
        tools.addWidget(select_all)
        clear_all = QPushButton("全不选")
        clear_all.setObjectName("ghost")
        clear_all.clicked.connect(lambda: self._check_all(False))
        tools.addWidget(clear_all)
        lay.addLayout(tools)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        self.group_grid = QGridLayout(host)
        self.group_grid.setContentsMargins(0, 0, 0, 0)
        self.group_grid.setSpacing(12)
        scroll.setWidget(host)
        lay.addWidget(scroll, 1)
        self._render_groups()
        return page

    def _build_detail_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        nav = QHBoxLayout()
        back = QPushButton("← 返回分类")
        back.setObjectName("ghost")
        back.clicked.connect(self._back_groups)
        nav.addWidget(back)
        self.group_title = QLabel("")
        self.group_title.setStyleSheet("font-weight:600; font-size:11pt;")
        nav.addWidget(self.group_title)
        nav.addStretch(1)
        lay.addLayout(nav)
        tools = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("按参数名 / 英文标识过滤…")
        self.search.textChanged.connect(lambda _=0: self._render_items())
        tools.addWidget(self.search, 1)
        select_all = QPushButton("全选本组")
        select_all.setObjectName("ghost")
        select_all.clicked.connect(lambda: self._check_group(True))
        tools.addWidget(select_all)
        clear_all = QPushButton("全不选本组")
        clear_all.setObjectName("ghost")
        clear_all.clicked.connect(lambda: self._check_group(False))
        tools.addWidget(clear_all)
        lay.addLayout(tools)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        self.items_grid = QGridLayout(host)
        self.items_grid.setContentsMargins(0, 0, 0, 0)
        self.items_grid.setSpacing(10)
        scroll.setWidget(host)
        lay.addWidget(scroll, 1)
        return page

    def _clear_grid(self, grid: QGridLayout) -> None:
        while grid.count():
            item = grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _render_groups(self) -> None:
        if not hasattr(self, "group_grid"):
            return
        self._clear_grid(self.group_grid)
        for index, label in enumerate(self._group_order):
            changes = self._groups[label]
            total = len(changes)
            selected = sum(1 for change in changes
                           if self._checked.get(self._change_key(change), True))
            scope = self._scope_of.get(label, "addon")
            detail = "Blender 偏好设置" if scope == "core" else "插件状态设置"

            card = QFrame()
            card.setObjectName("card")
            card.setMinimumHeight(150)
            lay = QVBoxLayout(card)
            lay.setContentsMargins(18, 14, 18, 14)
            lay.setSpacing(8)

            check = QCheckBox(label)
            check.setTristate(True)
            if selected == total:
                check.setCheckState(Qt.Checked)
            elif selected:
                check.setCheckState(Qt.PartiallyChecked)
            else:
                check.setCheckState(Qt.Unchecked)
            font = check.font()
            font.setPointSizeF(11.5)
            font.setBold(True)
            check.setFont(font)
            check.setToolTip("点击分类名称可全选 / 取消恢复该分类（部分选中时显示为半选）")
            check.clicked.connect(lambda _=False, name=label: self._toggle_group(name))
            lay.addWidget(check)

            enter = QPushButton(
                f"{detail}\n{total} 项设置 · 已选 {selected} 项    进入 →")
            enter.setObjectName("ghost")
            enter.setCursor(Qt.PointingHandCursor)
            enter.setMinimumHeight(64)
            enter.setToolTip("点击进入第三级页面，查看并选择具体参数")
            enter.clicked.connect(lambda _=False, name=label: self._open_group(name))
            lay.addWidget(enter)
            lay.addStretch(1)
            self.group_grid.addWidget(card, index // 2, index % 2)
        self.group_grid.setColumnStretch(0, 1)
        self.group_grid.setColumnStretch(1, 1)
        self.group_grid.setRowStretch(len(self._group_order) // 2 + 1, 1)

    def _toggle_group(self, label: str) -> None:
        changes = self._groups.get(label, [])
        all_on = all(self._checked.get(self._change_key(change), True)
                     for change in changes)
        for change in changes:
            self._checked[self._change_key(change)] = not all_on
        self._update_footer()

    def _open_group(self, label: str) -> None:
        self._current_group = label
        count = len(self._groups.get(label, []))
        self.group_title.setText(f"{label}（{count} 项）")
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._render_items()
        self.pages.setCurrentIndex(1)

    def _back_groups(self) -> None:
        self._render_groups()
        self.pages.setCurrentIndex(0)

    def _render_items(self) -> None:
        if not hasattr(self, "items_grid"):
            return
        self._clear_grid(self.items_grid)
        changes = self._groups.get(self._current_group, [])
        keyword = (self.search.text() or "").strip().lower()
        shown = 0
        for change in changes:
            key = self._change_key(change)
            label = prefs_values.property_label(change)
            hay = f"{label} {change.get('property','')}".lower()
            if keyword and keyword not in hay:
                continue
            card = self._item_card(change, key, label)
            self.items_grid.addWidget(card, shown // 2, shown % 2)
            shown += 1
        self.items_grid.setColumnStretch(0, 1)
        self.items_grid.setColumnStretch(1, 1)
        if shown == 0:
            empty = muted("没有匹配的参数。")
            self.items_grid.addWidget(empty, 0, 0, 1, 2)
        self.items_grid.setRowStretch(shown // 2 + 1, 1)

    def _item_card(self, change: dict, key: str, label: str) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)
        check = QCheckBox(label)
        check.setChecked(self._checked.get(key, True))
        check.setStyleSheet("font-weight:600; background:transparent;")
        check.setToolTip(f"英文标识：{change.get('property','')}")
        check.toggled.connect(lambda state, k=key: self._on_item_toggled(k, state))
        lay.addWidget(check)
        lay.addWidget(muted("保存值：" + self._value_text(change.get("current"))))
        lay.addWidget(muted("默认值：" + self._value_text(change.get("default"))))
        lay.addStretch(1)
        return card

    def _on_item_toggled(self, key: str, checked: bool) -> None:
        self._checked[key] = bool(checked)
        self._update_footer()

    def _check_all(self, checked: bool) -> None:
        for key in self._checked:
            self._checked[key] = bool(checked)
        if self.pages is not None and self.pages.currentIndex() == 1:
            self._render_items()
        self._update_footer()

    def _check_group(self, checked: bool) -> None:
        for change in self._groups.get(self._current_group, []):
            self._checked[self._change_key(change)] = bool(checked)
        self._render_items()
        self._update_footer()

    def _update_footer(self) -> None:
        count = len(self._selected_changes())
        self.restore_items.setText(f"恢复选中项（{count} 项）")
        if self._worker is None or not self._worker.isRunning():
            self.restore_items.setEnabled(count > 0)
        if getattr(self, "pages", None) is not None and self.pages.currentIndex() == 0:
            self._render_groups()

    def _selected_changes(self) -> list[dict]:
        return [change for change in self._changes
                if self._checked.get(self._change_key(change), True)]

    # ---------- 恢复 ----------
    def _restore_selected(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        if live_bridge.is_running(self.version):
            QMessageBox.warning(self, "无法恢复",
                                "该版本 Blender 正在运行，请先关闭 Blender 再恢复设置。")
            return
        selected = self._selected_changes()
        if not selected:
            QMessageBox.information(self, "未选择", "请至少勾选一项要恢复的设置。")
            return
        scopes = {}
        for change in selected:
            label = (change.get("category") if change.get("scope") == "core"
                     else f"插件 · {change.get('addon_name') or change.get('module') or ''}")
            scopes[str(label)] = scopes.get(str(label), 0) + 1
        detail = "\n".join(f"· {label}：{n} 项" for label, n in scopes.items())
        if QMessageBox.question(
            self, "恢复选中设置",
            f"将把这份设置快照中的 {len(selected)} 项设置写回 Blender {self.version.version}：\n\n"
            f"{detail}\n\n写回前会自动备份当前 userpref.blend，重启 Blender 后生效。继续吗？"
        ) != QMessageBox.Yes:
            return
        backup_path, error = prefs_backup.backup_current_prefs(self.ctx.store, self.version)
        if error:
            QMessageBox.critical(self, "已中止", f"{error}\n为避免风险，未做任何修改。")
            return

        items = []
        for change in selected:
            items.append({
                "key": change.get("key"),
                "scope": change.get("scope", "addon"),
                "target": change.get("target", ""),
                "module": change.get("module", ""),
                "property": change.get("property", ""),
                "value_type": change.get("value_type", ""),
                "is_array": bool(change.get("is_array")),
                "expected_current": change.get("current"),
                "desired": change.get("current"),
                "force": True,
            })
        self._pending_count = len(items)
        self._set_busy(True)
        self.status_note.setText("正在写回设置快照中的参数（已自动备份当前设置）…")
        exe = str(Path(self.version.exe))
        timeout = max(90.0, float(self.ctx.store.settings.get("test_timeout", 120) or 120))
        self._worker = ProgressWorker(
            lambda report: prefs_values.apply_preferences(
                exe, items, timeout,
                lambda percent, label: report(percent, 100, label)))
        self._worker.progress.connect(self._on_progress)
        self._worker.done.connect(self._restore_done)
        self._worker.failed.connect(self._restore_failed)
        self._worker.start()

    def _on_progress(self, done: int, total: int, label: str) -> None:
        self.progress.setRange(0, max(1, total))
        self.progress.setValue(done)
        if label:
            self.status_note.setText(str(label))

    def _restore_done(self, data: dict) -> None:
        self._set_busy(False)
        results = {str(r.get("key")): r for r in (data.get("results") or [])}
        failed = [key for key, r in results.items() if not r.get("ok")]
        if data.get("saved") and not failed:
            self.ctx.invalidate_enabled(self.version.exe)
            message = f"已从设置快照恢复 {self._pending_count} 项设置，重启 Blender 后生效"
            self.status_note.setText(message)
            self.restored.emit(message)
            QMessageBox.information(self, "恢复完成", message)
        else:
            lines = [f"· {key}：{(results.get(key) or {}).get('message', '失败')}"
                     for key in failed[:20]]
            head = "部分设置恢复失败。" if data.get("saved") else "恢复失败，未保存。"
            QMessageBox.warning(self, "恢复结果", head + ("\n\n" + "\n".join(lines) if lines else ""))
            self.status_note.setText(head)

    def _restore_failed(self, message: str, trace: str) -> None:
        self._set_busy(False)
        self.status_note.setText(f"恢复失败：{message}")
        QMessageBox.critical(self, "恢复失败", f"{message}\n\n{trace[-1000:]}")

    def _restore_full(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        owner = self.parent()
        if hasattr(owner, "restore_snapshot"):
            self.accept()
            owner.restore_snapshot(self.record)

    def _set_busy(self, busy: bool) -> None:
        self.progress.setVisible(busy)
        self.restore_all.setEnabled(not busy)
        if busy:
            self.restore_items.setEnabled(False)
        else:
            self._update_footer()

    def reject(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(self, "请稍候", "正在恢复设置，请等待完成后再关闭。")
            return
        super().reject()
