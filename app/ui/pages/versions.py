"""Blender 版本管理页。"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QHeaderView, QLabel,
                               QPushButton, QTableWidget, QVBoxLayout, QWidget)

from app.context import AppContext
from app.config import common_scan_dirs
from app.core.blender_probe import find_blender_exes, probe_blender, probe_to_version
from app.models import BlenderVersion, format_time
from app.ui.message_box import QMessageBox
from app.ui.widgets import (SectionTitle, adaptive_columns, install_adaptive_columns,
                            make_item, muted, open_path, setup_table)
from app.ui.pages import BasePage
from app.workers.tasks import FunctionWorker

VERSION_COLUMNS = [
    (0, 90, 150, None),    # 版本
    (1, 150, 460, None),   # 安装目录
    (2, 70, 90, None),     # 识别状态
    (3, 60, 80, None),     # 插件数量
    (4, 140, 175, None),   # 最近检测
    (5, 420, 420, 420),    # 操作
]


class VersionsPage(BasePage):
    def __init__(self, ctx: AppContext, window):
        super().__init__(ctx, window)
        self._worker: FunctionWorker | None = None
        self._fill_key = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        header = QHBoxLayout()
        header.addWidget(SectionTitle("Blender 版本管理"))
        header.addStretch()
        self.scan_button = QPushButton("自动扫描")
        self.scan_button.clicked.connect(self.auto_scan)
        self.add_button = QPushButton("添加安装目录")
        self.add_button.clicked.connect(self.add_folder)
        self.exe_button = QPushButton("添加 blender.exe")
        self.exe_button.setObjectName("ghost")
        self.exe_button.clicked.connect(self.add_exe)
        header.addWidget(self.scan_button)
        header.addWidget(self.add_button)
        header.addWidget(self.exe_button)
        layout.addLayout(header)

        layout.addWidget(muted("扫描会递归查找目录中的 blender.exe，并调用对应版本在后台读取真实版本号与插件目录。"
                               "版本号“路径推测”表示 Blender 未能返回信息，建议重新检测。注册版本不会修改 Blender 安装。"))

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["版本", "安装目录", "识别状态", "插件数量", "最近检测", "操作"])
        setup_table(self.table, row_height=48)
        install_adaptive_columns(self.table, VERSION_COLUMNS)
        self.table.cellDoubleClicked.connect(self._open_detail)
        layout.addWidget(self.table, 1)

        self.empty_tip = muted("尚未登记任何 Blender。点击“自动扫描”或“添加安装目录”。")
        layout.addWidget(self.empty_tip)
        self.ctx.versionsChanged.connect(self.fill)
        self.ctx.addonsChanged.connect(self.fill)

    def on_show(self) -> None:
        # 版本与插件数量没有变化时跳过重建表格，切页更快
        if self._fill_key_now() != self._fill_key:
            self.fill()

    def _fill_key_now(self):
        current = self.ctx.current_version()
        return (
            current.exe.lower() if current else "",
            tuple((version.exe.lower(), version.version, version.verified,
                   version.detected_at,
                   sum(not a.extra.get("shared_only") for a in (self.ctx.cached_addons(version) or [])))
                  for version in self.ctx.versions()),
        )

    # ---------- 填表 ----------
    def fill(self) -> None:
        versions = self.ctx.versions()
        self.table.setRowCount(len(versions))
        current = self.ctx.current_version()
        for row, version in enumerate(versions):
            self.table.setRowHeight(row, 48)
            exe_exists = Path(version.exe).exists()
            if not exe_exists:
                state_text, state_color = "文件失效", "#ff6b6b"
            elif version.verified:
                state_text, state_color = "已验证", "#3ecf8e"
            else:
                state_text, state_color = "路径推测", "#f2c14e"
            self.table.setItem(row, 0, make_item(version.version))
            self.table.setItem(row, 1, make_item(version.exe, tooltip=version.exe))
            status = make_item(state_text, state_color, tooltip=version.note or state_text)
            self.table.setItem(row, 2, status)
            count = "—"
            cached = self.ctx.cached_addons(version)
            if cached is not None:
                count = str(sum(not a.extra.get("shared_only") for a in cached))
            self.table.setItem(row, 3, make_item(count, align=Qt.AlignCenter,
                                                 tooltip="插件管理页扫描完成后显示数量"))
            self.table.setItem(row, 4, make_item(format_time(version.detected_at)))
            self.table.setCellWidget(row, 5, self._actions(version, current))
        self.empty_tip.setVisible(not versions)
        self._fill_key = self._fill_key_now()
        adaptive_columns(self.table, VERSION_COLUMNS, remeasure=True)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "table"):
            adaptive_columns(self.table, VERSION_COLUMNS)

    def _actions(self, version: BlenderVersion, current: BlenderVersion | None) -> QWidget:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(6)
        use = QPushButton("设为当前")
        use.setEnabled(not (current and current.exe.lower() == version.exe.lower()))
        use.clicked.connect(lambda _=False, v=version: self._set_current(v))
        check = QPushButton("重新检测")
        check.setObjectName("ghost")
        check.clicked.connect(lambda _=False, v=version: self._recheck(v))
        prefs = QPushButton("偏好设置")
        prefs.setObjectName("ghost")
        prefs.setToolTip("查看该版本的设置快照、插件安装/启用清单，或恢复偏好设置")
        prefs.clicked.connect(lambda _=False, v=version: self._open_prefs(v))
        folder = QPushButton("目录")
        folder.setObjectName("ghost")
        folder.clicked.connect(lambda _=False, v=version: open_path(str(Path(v.exe).parent)))
        remove = QPushButton("移除")
        remove.setObjectName("ghost")
        remove.clicked.connect(lambda _=False, v=version: self._remove(v))
        for button in (use, check, prefs, folder, remove):
            row.addWidget(button)
        return box

    # ---------- 操作 ----------
    def _set_current(self, version: BlenderVersion) -> None:
        self.ctx.set_current_version(version.exe)
        self.window.sync_version_combo()
        self.fill()

    def _open_detail(self, row: int, _column: int) -> None:
        versions = self.ctx.versions()
        if row >= len(versions):
            return
        version = versions[row]
        rows = [
            ("版本", version.version),
            ("可执行文件", version.exe),
            ("识别状态", "已验证" if version.verified else "路径推测"),
            ("Python", version.python_version or "—"),
            ("插件目录", version.addons_dir or "—"),
            ("Extensions 目录", version.extensions_dir or "—"),
            ("配置目录", version.config_dir or "—"),
            ("仓库", "；".join(f"{k} → {v}" for k, v in version.repo_dirs.items()) or "—"),
            ("最近检测", format_time(version.detected_at)),
            ("备注", version.note or "—"),
        ]
        self.window.show_text_dialog(f"Blender {version.version}", rows, path_to_open=version.exe)

    def _open_prefs(self, version: BlenderVersion) -> None:
        """打开偏好设置窗口：快照历史 + 偏好参数 + 恢复。"""
        from app.ui.prefs_dialog import PreferencesDialog

        PreferencesDialog(self.ctx, version, self).exec()

    def _remove(self, version: BlenderVersion) -> None:
        if QMessageBox.question(self, "移除版本登记",
                                f"只从管理器中移除 Blender {version.version} 的登记？\n\n"
                                "不会删除 Blender 软件、插件或偏好设置。") != QMessageBox.Yes:
            return
        self.ctx.store.remove_version(version.exe)
        if self.ctx.current_version_exe.lower() == version.exe.lower():
            self.ctx.current_version_exe = ""
        self.ctx.invalidate_addons(version.exe)
        self.ctx.versionsChanged.emit()
        self.window.sync_version_combo()

    def _merge_probed(self, items: list[dict]) -> int:
        versions = self.ctx.versions()
        existing = {v.exe.lower(): v for v in versions}
        added = 0
        for info in items:
            old = existing.get(info["exe"].lower())
            version = probe_to_version(info, old.uid if old else "")
            self.ctx.store.upsert_version(version)
            if old is None:
                added += 1
        self.ctx.versionsChanged.emit()
        return added

    def _recheck(self, version: BlenderVersion) -> None:
        self._start_probe([version.exe], f"正在重新检测 Blender {version.version}…")

    def auto_scan(self) -> None:
        roots = [str(x) for x in common_scan_dirs()]
        settings_dirs = self.ctx.store.settings.get("scan_dirs", [])
        if isinstance(settings_dirs, list):
            roots.extend(str(x) for x in settings_dirs if x)
        roots = list(dict.fromkeys(roots))
        if not roots:
            QMessageBox.information(self, "没有可扫描目录", "请在设置中心添加扫描目录，或手动添加 Blender 安装目录。")
            return
        self._start_probe(roots, "正在扫描 Blender 安装目录…")

    def _start_probe(self, paths: list[str], message: str) -> None:
        if self._worker and self._worker.isRunning():
            QMessageBox.information(self, "请稍候", "上一次扫描还未完成。")
            return
        self._set_busy(True)
        self._task_token = self.window.begin_task(message, 0, timeout=900)
        self.ctx.statusMessage.emit(message)
        self._worker = FunctionWorker(self._probe_job, paths)
        self._worker.done.connect(self._probe_done)
        self._worker.failed.connect(self._probe_failed)
        self._worker.start()

    def _probe_job(self, paths: list[str]) -> list[dict]:
        exes: list[Path] = []
        for raw in paths:
            path = Path(raw)
            if path.is_file() and path.suffix.lower() == ".exe":
                exes.append(path)
            elif path.is_dir():
                exes.extend(find_blender_exes(path))
        unique = []
        seen = set()
        for exe in exes:
            key = str(exe.resolve()).lower()
            if key not in seen:
                seen.add(key)
                unique.append(exe)
        return [probe_blender(exe) for exe in unique]

    def _probe_done(self, items: list[dict]) -> None:
        self._set_busy(False)
        token = getattr(self, "_task_token", None)
        self._task_token = None
        added = self._merge_probed(items)
        self.window.sync_version_combo()
        failed = [x for x in items if not x.get("verified")]
        text = f"扫描到 {len(items)} 个 Blender 可执行文件，新增登记 {added} 个。"
        if failed:
            text += f"\n其中 {len(failed)} 个未能读取版本号，已按目录名推测，可在列表中“重新检测”。"
        self.window.end_task(token, message=text.replace("\n", " "), failed=bool(failed))
        self.ctx.statusMessage.emit(text.replace("\n", " "))
        QMessageBox.information(self, "扫描完成", text)

    def _probe_failed(self, message: str, trace: str) -> None:
        self._set_busy(False)
        token = getattr(self, "_task_token", None)
        self._task_token = None
        self.window.fail_task(token, f"扫描失败：{message}")
        QMessageBox.critical(self, "扫描失败", f"{message}\n\n{trace[-1500:]}")

    def add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择 Blender 安装目录（可包含多个版本）")
        if not folder:
            return
        self._start_probe([folder], f"正在扫描 {folder} …")

    def add_exe(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 blender.exe", "", "Blender (blender.exe)")
        if not path:
            return
        self._start_probe([path], "正在读取 Blender 信息…")

    def _set_busy(self, busy: bool) -> None:
        self.scan_button.setEnabled(not busy)
        self.add_button.setEnabled(not busy)
        self.exe_button.setEnabled(not busy)
