"""插件安装页：ZIP / 文件夹 / 单文件，结构识别、目标位置选择、覆盖备份。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QGridLayout, QGroupBox,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QVBoxLayout, QWidget, QScrollArea, QLayout)

from app.context import AppContext
from app.ui.message_box import QMessageBox
from app.core import addon_toggle, backup
from app.core.installer import _read_manifest_from_dir, _sanitize_folder
from app.core.file_ops import target_path
from app.core.installer import (ArchiveAnalysis, analyze_zip, install_folder, install_py,
                                install_root, install_zip)
from app.models import AddonInfo, KIND_LABELS, format_time
from app.ui.pages import BasePage
from app.ui.widgets import (QComboBox, SectionTitle, make_item, muted, open_path, setup_table,
                            reveal_folder)
from app.workers.tasks import FunctionWorker


class InstallPage(BasePage):
    def __init__(self, ctx: AppContext, window):
        super().__init__(ctx, window)
        self.source_path = ""
        self.source_kind = ""   # zip / folder / py
        self.analysis: ArchiveAnalysis | None = None
        self._worker: FunctionWorker | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        header = QHBoxLayout()
        header.addWidget(SectionTitle("插件安装"))
        header.addStretch()
        self.zip_button = QPushButton("选择 ZIP")
        self.zip_button.clicked.connect(self.choose_zip)
        self.folder_button = QPushButton("选择插件文件夹")
        self.folder_button.setObjectName("ghost")
        self.folder_button.clicked.connect(self.choose_folder)
        self.py_button = QPushButton("选择 .py 文件")
        self.py_button.setObjectName("ghost")
        self.py_button.clicked.connect(self.choose_py)
        for button in (self.zip_button, self.folder_button, self.py_button):
            header.addWidget(button)
        layout.addLayout(header)

        layout.addWidget(muted("安装只复制文件，不执行插件代码；ZIP 会检查越界路径。"
                               "覆盖同名插件前会自动备份到备份目录。安装前请确认目标 Blender 版本。"))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        panel = QWidget()
        body = QVBoxLayout(panel)
        body.setContentsMargins(0, 0, 6, 0)
        body.setSizeConstraint(QLayout.SetMinimumSize)
        scroll.setWidget(panel)
        layout.addWidget(scroll, 1)
        source_box = QGroupBox("安装来源")
        source_layout = QVBoxLayout(source_box)
        self.source_edit = QLineEdit()
        self.source_edit.setReadOnly(True)
        self.source_edit.setPlaceholderText("尚未选择 ZIP、插件文件夹或 .py 文件")
        source_layout.addWidget(self.source_edit)
        self.source_tip = muted("选择文件后会自动识别插件结构、类型与目标安装位置。")
        source_layout.addWidget(self.source_tip)
        body.addWidget(source_box)

        self.analysis_box = QGroupBox("结构识别")
        grid = QGridLayout(self.analysis_box)
        grid.setColumnStretch(1, 1)
        self.fields = {}
        labels = [
            ("kind", "插件类型"), ("name", "插件名称"), ("version", "插件版本"),
            ("module", "模块名"), ("root", "包内根目录"), ("files", "文件数量 / 大小"),
            ("target", "目标位置"), ("notes", "识别提示"),
        ]
        for row, (key, title) in enumerate(labels):
            key_label = QLabel(title)
            key_label.setObjectName("muted")
            value = QLabel("—")
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(key_label, row, 0, Qt.AlignTop)
            grid.addWidget(value, row, 1)
            self.fields[key] = value
        body.addWidget(self.analysis_box)
        self.analysis_box.hide()
        body.addStretch()

        options = QGroupBox("安装选项")
        options_layout = QHBoxLayout(options)
        options_layout.addWidget(QLabel("安装位置"))
        self.mode_combo = QComboBox()
        self._modes_key: tuple | None = None
        self._refresh_modes(None)
        self.mode_combo.currentIndexChanged.connect(self._update_target)
        options_layout.addWidget(self.mode_combo)
        self.overwrite = QCheckBox("覆盖同名插件（覆盖前自动备份）")
        options_layout.addWidget(self.overwrite)
        options_layout.addStretch()
        self.install_button = QPushButton("安装插件")
        self.install_button.clicked.connect(self.do_install)
        self.log_button = QPushButton("打开日志目录")
        self.log_button.setObjectName("ghost")
        self.log_button.clicked.connect(self.open_log_dir)
        options_layout.addWidget(self.log_button)
        options_layout.addWidget(self.install_button)
        layout.addWidget(options)

        self.result_box = QGroupBox("安装结果")
        result_layout = QVBoxLayout(self.result_box)
        self.result_label = QLabel("尚未安装。")
        self.result_label.setWordWrap(True)
        self.result_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        result_layout.addWidget(self.result_label)
        self.result_path = QLineEdit()
        self.result_path.setReadOnly(True)
        result_layout.addWidget(self.result_path)
        result_actions = QHBoxLayout()
        self.enable_button = QPushButton("立即启用")
        self.enable_button.setEnabled(False)
        self.enable_button.clicked.connect(self.enable_installed)
        self.open_button = QPushButton("打开安装目录")
        self.open_button.setObjectName("ghost")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(lambda: reveal_folder(self.result_path.text()))
        result_actions.addWidget(self.enable_button)
        result_actions.addWidget(self.open_button)
        result_actions.addStretch()
        result_layout.addLayout(result_actions)
        layout.addWidget(self.result_box)
        self.ctx.versionsChanged.connect(self._update_target)

    def on_show(self) -> None:
        self._update_target()

    # ---------- 选择文件 ----------
    def choose_zip(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择插件 ZIP", "", "ZIP 插件包 (*.zip)")
        if path:
            self._set_source(path, "zip")

    def choose_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择解压后的插件文件夹")
        if path:
            self._set_source(path, "folder")

    def choose_py(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择单文件插件", "", "Python 插件 (*.py)")
        if path:
            self._set_source(path, "py")

    def _set_source(self, path: str, kind: str) -> None:
        if self._worker and self._worker.isRunning():
            return
        self.overwrite.setChecked(False)
        self.analysis_box.show()
        self.analysis = None
        self.result_path.clear()
        self.result_label.setText("尚未安装。")
        self.enable_button.setEnabled(False)
        self.open_button.setEnabled(False)
        self.source_path = path
        self.source_kind = kind
        self.source_edit.setText(path)
        self.install_button.setEnabled(True)
        self._analyze()

    def _analyze(self) -> None:
        if not self.source_path:
            return
        try:
            if self.source_kind == "zip":
                self.analysis = analyze_zip(self.source_path)
                self.source_tip.setText(self.analysis.summary())
                info = {
                    "kind": KIND_LABELS.get(self.analysis.kind, "未知"),
                    "name": self.analysis.plugin_name,
                    "version": self.analysis.version,
                    "module": self.analysis.module_name,
                    "root": self.analysis.root_prefix or "（压缩包根目录）",
                    "files": f"{self.analysis.file_count} 个 / {self.analysis.size_bytes / 1024:.0f} KB",
                    "notes": "；".join(self.analysis.notes) or "无",
                }
            else:
                self.analysis = None
                folder = Path(self.source_path)
                manifest = (folder / "blender_manifest.toml") if folder.is_dir() else None
                kind = "extension" if manifest and manifest.exists() else (
                    "legacy" if folder.is_dir() else "module")
                info = {
                    "kind": KIND_LABELS.get(kind, "未知"),
                    "name": folder.name,
                    "version": "—",
                    "module": folder.name if folder.is_dir() else folder.stem,
                    "root": "—",
                    "files": "—",
                    "notes": "安装时按目录内 __init__.py / blender_manifest.toml 再次校验",
                }
            for key, value in info.items():
                self.fields[key].setText(str(value))
            self._update_target()
        except Exception as exc:
            QMessageBox.warning(self, "分析失败", str(exc))

    def _kind(self) -> str:
        if self.analysis:
            return self.analysis.kind
        if not self.source_path:
            return "unknown"
        path = Path(self.source_path)
        if self.source_kind == "py":
            return "module"
        if path.is_dir() and (path / "blender_manifest.toml").exists():
            return "extension"
        return "legacy"

    def _short_dir(self, path: str, limit: int = 44) -> str:
        text = str(path)
        if len(text) <= limit:
            return text
        return text[:18] + "…" + text[-22:]

    def _refresh_modes(self, version) -> None:
        """安装位置与 Blender 自身脚本目录 + 插件管理里登记的目录保持一致。"""
        options: list[tuple[str, str, str]] = [
            ("自动判断（按插件结构）", "auto", "根据插件是传统结构还是扩展结构，自动对应到该 Blender 版本的目录"),
        ]
        if version is not None:
            seen: set[str] = set()
            addons_key = (version.addons_dir or "").lower()
            raw_extra = self.ctx.store.settings.get("extra_addon_dirs", [])
            extras = [str(x) for x in raw_extra if x] if isinstance(raw_extra, list) else []
            roots = [version.addons_dir] + extras
            for raw in roots:
                if not raw:
                    continue
                key = str(raw).lower()
                if key in seen:
                    continue
                seen.add(key)
                is_default = key == addons_key
                mode = "legacy" if is_default else f"dir:{raw}"
                label = ("默认插件目录：" if is_default else "插件目录：") + self._short_dir(raw)
                options.append((label, mode, f"Blender {version.version} 的插件安装目录：\n{raw}"))
            repo = (version.repo_dirs or {}).get("user_default", "")
            ext_root = repo or version.extensions_dir
            if version.major_minor >= (4, 2) and ext_root:
                options.append((
                    "Extensions 目录（与 Blender 扩展仓库一致）", "extension",
                    f"Blender {version.version} 的扩展安装位置：\n{ext_root}"))
        key = tuple((label, mode, tip) for label, mode, tip in options)
        if key == self._modes_key:
            return
        self._modes_key = key
        previous = self.mode_combo.currentData()
        self.mode_combo.blockSignals(True)
        self.mode_combo.clear()
        for label, mode, tip in options:
            self.mode_combo.addItem(label, mode)
            self.mode_combo.setItemData(self.mode_combo.count() - 1, tip, Qt.ToolTipRole)
        available = [mode for _label, mode, _tip in options]
        preferred = previous if previous in available else (
            self.ctx.store.settings.get("default_install_mode", "auto") or "auto")
        if preferred not in available:
            preferred = "auto"
        self.mode_combo.setCurrentIndex(available.index(preferred))
        self.mode_combo.blockSignals(False)

    def _update_target(self) -> None:
        version = self.ctx.current_version()
        self._refresh_modes(version)
        if not version:
            self.fields["target"].setText("请先在“Blender 版本”页添加并选择版本")
            self.install_button.setEnabled(False)
            return
        self.install_button.setEnabled(bool(self.source_path))
        try:
            root = install_root(version, self._kind(), self.mode_combo.currentData() or "auto")
            if self.source_path:
                src = Path(self.source_path)
                if self.analysis:
                    name = (self.analysis.module_name + ".py" if self.analysis.kind == "module"
                            else _sanitize_folder(self.analysis.module_name))
                elif self.source_kind == "folder":
                    name = _sanitize_folder(str(_read_manifest_from_dir(src).get("id") or src.name))
                else:
                    name = src.name
                root = target_path(root, name)
            hint = "（已存在）" if self.source_path and root.exists() else ""
            self.fields["target"].setText(f"Blender {version.version} → {root}{hint}")
        except Exception as exc:
            self.install_button.setEnabled(False)
            self.fields["target"].setText(f"无法确定安装位置：{exc}")

    # ---------- 安装 ----------
    def do_install(self) -> None:
        version = self.ctx.current_version()
        if not version:
            QMessageBox.information(self, "未选择版本", "请先选择 Blender 版本。")
            return
        if not self.source_path:
            QMessageBox.information(self, "未选择插件", "请先选择 ZIP、文件夹或 .py 文件。")
            return
        if self._worker and self._worker.isRunning():
            QMessageBox.information(self, "请稍候", "正在安装上一个插件。")
            return
        mode = self.mode_combo.currentData() or "auto"
        kind = self._kind()
        if kind == "extension" and mode == "auto" and version.major_minor < (4, 2):
            QMessageBox.warning(self, "版本不支持扩展",
                                f"Blender {version.version} 没有 Extensions 系统。\n"
                                "如果该插件同时包含传统结构，可改选“传统插件目录”。")
            return
        if self.overwrite.isChecked() and QMessageBox.question(
                self, "确认允许覆盖", "若下列位置已存在插件，将先备份再替换。继续安装吗？\n" +
                self.fields["target"].text()) != QMessageBox.Yes:
            return
        self._installed_version = version
        self.enable_button.setEnabled(False)
        self.open_button.setEnabled(False)
        self.result_path.clear()
        self.result_label.setText("正在安装…")
        self.install_button.setEnabled(False)
        self._task_token = self.window.begin_task("正在安装插件", 0, timeout=900)
        settings = self.ctx.store.settings
        self._worker = FunctionWorker(
            self._install_job, version, mode, self.source_path, self.source_kind,
            self.overwrite.isChecked(), settings.get("backup_dir", ""), settings.get("log_dir", ""),
            self.analysis)
        self._worker.done.connect(self._install_done)
        self._worker.failed.connect(self._install_failed)
        self._worker.start()

    def _install_job(self, version, mode, source_path, source_kind, overwrite, backup_dir, log_dir, analysis):
        def before_replace(path: Path, info: AddonInfo) -> str:
            from app.core.addon_scan import preview_addon
            info = preview_addon(path) or info
            record = backup.backup_path(path, info.module, info.name, info.version, info.kind,
                                        version.version, backup_dir, note="覆盖安装前自动备份")
            self.ctx.store.add_backup(record)
            return record.id

        if source_kind == "zip":
            result = install_zip(version, source_path, mode, overwrite, before_replace, log_dir, analysis)
        elif source_kind == "folder":
            result = install_folder(version, source_path, mode, overwrite, before_replace, log_dir)
        else:
            result = install_py(version, source_path, overwrite, before_replace, log_dir, mode=mode)

        return result

    def _install_done(self, result: dict[str, Any]) -> None:
        token = getattr(self, "_task_token", None)
        self._task_token = None
        self.window.end_task(token, message="安装完成" if result.get("ok") else "安装失败",
                             failed=not result.get("ok"))
        self.install_button.setEnabled(True)
        self.overwrite.setChecked(False)
        if result.get("ok"):
            self.result_label.setText(f"安装成功。模块：{result.get('module', '')}\n"
                                      f"{result.get('message', '')}")
            self.result_path.setText(result.get("installed_path", ""))
            self.enable_button.setEnabled(True)
            self.open_button.setEnabled(True)
            version = self._installed_version
            if version:
                self.ctx.invalidate_addons(version.exe)
                self.ctx.invalidate_enabled(version.exe)
            self.ctx.addonsChanged.emit()
            QMessageBox.information(self, "安装完成",
                                    f"插件已安装到：\n{result.get('installed_path', '')}\n\n"
                                    "建议立即执行一次后台加载测试，再决定是否启用。")
        else:
            self.result_label.setText(result.get("message", "安装失败"))
            self.result_path.setText("")
            log = result.get("log_path", "")
            text = result.get("message", "安装失败")
            if log:
                text += f"\n\n安装日志：{log}"
            QMessageBox.critical(self, "安装失败", text)
        self._update_target()

    def _install_failed(self, message: str, trace: str) -> None:
        token = getattr(self, "_task_token", None)
        self._task_token = None
        self.window.fail_task(token, f"安装/启用失败：{message}")
        self.result_label.setText(message)
        self.enable_button.setEnabled(bool(self.result_path.text()))
        self.install_button.setEnabled(True)
        QMessageBox.critical(self, "安装失败", f"{message}\n\n{trace[-1200:]}")

    def enable_installed(self) -> None:
        version = self.ctx.current_version()
        if not version:
            return
        if getattr(self, "_worker", None) and self._worker.isRunning():
            return
        if version.exe.lower() != getattr(self, "_installed_version", version).exe.lower():
            QMessageBox.warning(self, "已切换版本", "请切回刚才安装插件的 Blender 版本再启用。")
            return
        installed = Path(self.result_path.text()).resolve()
        addons = self.ctx.addons(version, force=True)
        addon = next((a for a in addons if Path(a.path).resolve() == installed), None)
        if not addon:
            QMessageBox.warning(self, "未找到插件", "安装完成但扫描不到该插件，请点击插件管理页“重新扫描”。")
            return
        plan = addon_toggle.plan(version)
        if plan["mode"] == addon_toggle.MODE_LIVE:
            ask = ("将在你正在运行的 Blender 里直接启用并保存偏好，通常不到 1 秒。\n"
                   "不会另起 Blender 进程。")
        elif plan["mode"] == addon_toggle.MODE_BLOCKED:
            QMessageBox.warning(
                self, "无法直接启用",
                f"Blender 正在运行，但{plan['reason']}。\n\n"
                "为避免覆盖你当前界面的偏好设置，管理器不会另起后台 Blender。\n"
                "可以：① 在这个 Blender 里手动启用；② 关闭该 Blender 后再操作；"
                "③ 到「设置中心 → 实时状态桥接」更新桥接并重启 Blender。")
            return
        else:
            ask = ("该版本 Blender 当前没有运行，将通过后台进程启用；"
                   "启动时要加载已启用插件，可能耗时较长。")
        if QMessageBox.question(self, "启用插件", f"启用：{addon.name}\n\n{ask}\n\n继续吗？") != QMessageBox.Yes:
            return
        self.enable_button.setEnabled(False)
        self._task_token = self.window.begin_task("正在启用插件", 0, timeout=900)
        settings = self.ctx.store.settings
        timeout = max(180.0, float(settings.get("test_timeout", 120)) * 2)
        self._worker = FunctionWorker(self._enable_job, version, addon, timeout,
                                      settings.get("log_dir", ""), plan["mode"])
        self._worker.done.connect(self._toggle_done)
        self._worker.failed.connect(self._install_failed)
        self._worker.start()

    def _enable_job(self, version, addon, timeout: float, log_dir: str, mode: str) -> dict:
        used_mode, results = addon_toggle.toggle(version, [addon], True, timeout, log_dir, mode)
        result = dict(results[0][1]) if results else {"ok": False, "message": "没有执行结果"}
        result["mode"] = used_mode
        result["mode_text"] = addon_toggle.MODE_TEXT.get(used_mode, used_mode)
        return result

    def _toggle_done(self, result: dict) -> None:
        token = getattr(self, "_task_token", None)
        self._task_token = None
        self.window.end_task(token, message="已启用插件" if result.get("ok") else "启用未成功",
                             failed=not result.get("ok"))
        self.enable_button.setEnabled(True)
        version = self._installed_version
        if version:
            self.ctx.invalidate_enabled(version.exe)
            self.ctx.invalidate_addons(version.exe)
        self.ctx.addonsChanged.emit()
        detail = f"方式：{result.get('mode_text', '')}\n{result.get('message', '')}"
        if result.get("ok"):
            QMessageBox.information(self, "已启用", f"{detail}\n\n日志：{result.get('log_path', '')}")
        else:
            QMessageBox.warning(self, "启用未成功", f"{detail}\n\n日志：{result.get('log_path', '')}")

    def open_log_dir(self) -> None:
        path = self.ctx.store.settings.get("log_dir", "")
        if path:
            open_path(path)
