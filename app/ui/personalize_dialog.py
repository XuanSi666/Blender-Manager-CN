"""个性化对话框：壁纸 / 软件图标 / 常规设置的快速编辑。

都遵循“先预览、确认后再写入设置”的模式：
- 壁纸：选文件或调滑块时立刻在主窗口背景上实时预览，点“应用并保存”才持久化；
- 图标：选文件后在对话框里预览大图，点“应用”才更换标题栏 / 任务栏 / 托盘图标；
- 常规设置：改完点“保存”写回 manager.json。
取消时会恢复到打开前的状态，不会留下半成品。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QPushButton,
                               QSlider, QSpinBox, QVBoxLayout, QWidget)

from app.ui.message_box import QMessageBox
from app.ui.wallpaper import make_app_icon
from app.ui.widgets import ThemedDialog, muted

WALLPAPER_FILTER = ("视频 / 动图 / 图片 "
                    "(*.mp4 *.webm *.mov *.m4v *.mkv *.avi *.gif "
                    "*.png *.jpg *.jpeg *.webp *.bmp)")
ICON_FILTER = "图标 / 图片 (*.ico *.png *.jpg *.jpeg *.bmp *.webp)"


def _short_name(path: str, max_len: int = 42) -> str:
    if not path:
        return "未设置"
    name = Path(path).name
    return name if len(name) <= max_len else name[:max_len - 1] + "…"


class WallpaperDialog(ThemedDialog):
    """动态壁纸 / 背景设置：选本地视频或图片，实时预览，再保存。"""

    def __init__(self, window):
        super().__init__(window)
        self._window = window
        settings = window.ctx.store.settings
        self._orig_path = str(settings.get("wallpaper_path") or "")
        self._orig_darkness = int(settings.get("wallpaper_darkness", 35))
        self._orig_blur = int(settings.get("wallpaper_blur", 0) or 0)
        self._dirty = False
        self.setWindowTitle("壁纸与背景")
        self.resize(520, 360)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(12)

        # 预览缩略图（镜像主窗口当前壁纸）
        preview_row = QHBoxLayout()
        self.preview = QLabel("暂无壁纸")
        self.preview.setFixedSize(220, 124)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet(
            "background:rgba(255,255,255,0.04); border:1px solid rgba(255,255,255,0.12);"
            "border-radius:8px; color:rgba(220,230,245,0.5);")
        preview_row.addWidget(self.preview)
        info = QVBoxLayout()
        self.name_label = QLabel(_short_name(self._orig_path))
        self.name_label.setStyleSheet("font-weight:600;")
        self.name_label.setWordWrap(True)
        info.addWidget(self.name_label)
        self.status_label = muted("选择本地视频或图片，铺满主窗口背景。")
        self.status_label.setWordWrap(True)
        info.addWidget(self.status_label)
        info.addStretch(1)
        preview_row.addLayout(info, 1)
        layout.addLayout(preview_row)

        form = QFormLayout()
        self.pick_button = QPushButton("选择视频或图片…")
        self.pick_button.clicked.connect(self._pick_file)
        form.addRow("壁纸素材", self.pick_button)

        self.darkness = QSlider(Qt.Horizontal)
        self.darkness.setRange(0, 100)
        self.darkness.setValue(self._orig_darkness)
        self.darkness_value = muted(f"{self._orig_darkness}")
        self.darkness.setToolTip("数值越大，背景压得越暗，面板上的文字越清晰")
        dark_row = QHBoxLayout()
        dark_row.addWidget(self.darkness, 1)
        dark_row.addWidget(self.darkness_value)
        dark_widget = QWidget(); dark_widget.setLayout(dark_row)
        form.addRow("暗化强度", dark_widget)
        self.darkness.valueChanged.connect(self._on_darkness)

        self.blur = QSlider(Qt.Horizontal)
        self.blur.setRange(0, 100)
        self.blur.setValue(self._orig_blur)
        self.blur_value = muted(f"{self._orig_blur}")
        self.blur.setToolTip("虚化背景，弱化细节让前景更突出（缩放实现，零 GPU 依赖）")
        blur_row = QHBoxLayout()
        blur_row.addWidget(self.blur, 1)
        blur_row.addWidget(self.blur_value)
        blur_widget = QWidget(); blur_widget.setLayout(blur_row)
        form.addRow("背景虚化", blur_widget)
        self.blur.valueChanged.connect(self._on_blur)
        layout.addLayout(form)

        layout.addWidget(muted(
            "壁纸会铺满整个主窗口，半透明侧边栏 / 顶栏 / 卡片会透出动态画面。"
            "支持 mp4 / webm / mov / mkv / avi / gif / png / jpg 等本地文件，完全离线播放。"
            "若当前不是玻璃主题，面板不透，壁纸可能看不到——建议先用“界面主题”切到深空玻璃。"))
        layout.addStretch(1)

        buttons = QHBoxLayout()
        clear_btn = QPushButton("清除壁纸")
        clear_btn.setObjectName("ghost")
        clear_btn.clicked.connect(self._clear)
        buttons.addWidget(clear_btn)
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("ghost")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("应用并保存")
        ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        layout.addLayout(buttons)

        # 新帧到达时刷新这里的缩略图
        if window.wallpaper is not None:
            window.wallpaper.frameChanged.connect(self._refresh_thumb)
        self._refresh_thumb()

    # ---------- 交互 ----------
    def _refresh_thumb(self) -> None:
        engine = self._window.wallpaper
        if engine is None:
            return
        thumb = engine.thumbnail(QSize(220, 124))
        if thumb.isNull():
            self.preview.setPixmap(QPixmap())
            self.preview.setText("暂无壁纸")
            self.status_label.setText("选择本地视频或图片，铺满主窗口背景。")
        else:
            self.preview.setPixmap(thumb)
            self.preview.setText("")
            kind = engine.kind()
            kind_text = {"video": "视频", "gif": "动图", "image": "图片"}.get(kind, kind)
            self.status_label.setText(f"正在预览：{kind_text} · {_short_name(engine.path())}")

    def _pick_file(self) -> None:
        start_dir = str(Path(self._orig_path).parent) if self._orig_path else ""
        path, _ = QFileDialog.getOpenFileName(self, "选择壁纸", start_dir, WALLPAPER_FILTER)
        if not path:
            return
        self.name_label.setText(_short_name(path))
        self._window.apply_wallpaper(path=path, persist=False)
        self._dirty = True
        self._refresh_thumb()

    def _on_darkness(self, value: int) -> None:
        self.darkness_value.setText(str(value))
        self._window.apply_wallpaper(darkness=value, persist=False)
        self._dirty = True

    def _on_blur(self, value: int) -> None:
        self.blur_value.setText(str(value))
        self._window.apply_wallpaper(blur=value, persist=False)
        self._dirty = True

    def _clear(self) -> None:
        self.name_label.setText("未设置")
        self._window.clear_wallpaper(persist=False)
        self._dirty = True
        self._refresh_thumb()

    def accept(self) -> None:  # noqa: N802
        path = self._window.wallpaper.path() if self._window.wallpaper else ""
        self._window.apply_wallpaper(
            path=path, darkness=self.darkness.value(),
            blur=self.blur.value(), persist=True)
        self._dirty = False
        super().accept()

    def reject(self) -> None:  # noqa: N802
        if self._dirty:
            # 取消预览：恢复到打开前的壁纸，不写设置
            self._window.apply_wallpaper(
                path=self._orig_path, darkness=self._orig_darkness,
                blur=self._orig_blur, persist=False)
        super().reject()


class IconDialog(ThemedDialog):
    """软件图标更换：先在对话框预览，确认后应用到标题栏 / 任务栏 / 托盘。"""

    def __init__(self, window):
        super().__init__(window)
        self._window = window
        settings = window.ctx.store.settings
        self._orig_path = str(settings.get("app_icon_path") or "")
        self._candidate = self._orig_path
        self._dirty = False
        self.setWindowTitle("软件图标")
        self.resize(420, 260)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)

        top = QHBoxLayout()
        self.preview = QLabel()
        self.preview.setFixedSize(96, 96)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet(
            "background:rgba(255,255,255,0.04); border:1px solid rgba(255,255,255,0.12);"
            "border-radius:12px;")
        top.addWidget(self.preview)
        info = QVBoxLayout()
        self.name_label = QLabel(_short_name(self._candidate) or "默认图标")
        self.name_label.setStyleSheet("font-weight:600;")
        info.addWidget(self.name_label)
        tip = muted("图标可自定义，支持 png / ico / jpg；应用后标题栏、任务栏与托盘同步更换。")
        tip.setWordWrap(True)
        info.addWidget(tip)
        info.addStretch(1)
        top.addLayout(info, 1)
        layout.addLayout(top)

        buttons_row = QHBoxLayout()
        pick = QPushButton("选择图标…")
        pick.clicked.connect(self._pick)
        reset = QPushButton("恢复默认")
        reset.setObjectName("ghost")
        reset.clicked.connect(self._reset)
        buttons_row.addWidget(pick)
        buttons_row.addWidget(reset)
        buttons_row.addStretch(1)
        layout.addLayout(buttons_row)

        layout.addStretch(1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("ghost")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("应用")
        ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        layout.addLayout(buttons)

        self._refresh_preview()

    def _refresh_preview(self) -> None:
        icon = make_app_icon(self._candidate)
        self.preview.setPixmap(icon.pixmap(80, 80))
        self.name_label.setText(_short_name(self._candidate) if self._candidate else "默认图标 · 橙蓝齿轮")

    def _pick(self) -> None:
        start_dir = str(Path(self._candidate).parent) if self._candidate else ""
        path, _ = QFileDialog.getOpenFileName(self, "选择图标", start_dir, ICON_FILTER)
        if not path:
            return
        icon = QIcon(path)
        if icon.isNull() or icon.pixmap(64, 64).isNull():
            QMessageBox.warning(self, "无法读取图标", "所选文件不是有效的图片或图标。")
            return
        self._candidate = path
        self._refresh_preview()
        # 实时预览到标题栏 / 任务栏 / 托盘，但不写设置；点“应用”才保存
        self._window.apply_app_icon(path, persist=False)
        self._dirty = True

    def _reset(self) -> None:
        self._candidate = ""
        self._refresh_preview()
        self._window.apply_app_icon("", persist=False)
        self._dirty = True

    def accept(self) -> None:  # noqa: N802
        self._window.apply_app_icon(self._candidate, persist=True)
        self._dirty = False
        super().accept()

    def reject(self) -> None:  # noqa: N802
        if self._dirty:
            # 取消：恢复原图标
            self._window.apply_app_icon(self._orig_path, persist=False)
        super().reject()


class GeneralDialog(ThemedDialog):
    """常规设置快速编辑：测试超时 / 并发 / 通知 / 自动保存。"""

    def __init__(self, window):
        super().__init__(window)
        self._window = window
        settings = window.ctx.store.settings
        self.setWindowTitle("常规设置")
        self.resize(440, 280)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 18)
        form = QFormLayout()

        self.timeout = QSpinBox()
        self.timeout.setRange(10, 600)
        self.timeout.setSuffix(" 秒")
        self.timeout.setValue(int(settings.get("test_timeout", 120) or 120))
        form.addRow("单个测试超时", self.timeout)

        self.concurrency = QSpinBox()
        self.concurrency.setRange(1, 8)
        self.concurrency.setValue(int(settings.get("test_concurrency", 2) or 2))
        form.addRow("并发测试数", self.concurrency)

        self.notify = QCheckBox("测试完成后弹出通知")
        self.notify.setChecked(bool(settings.get("notify_on_test_finish", True)))
        form.addRow("", self.notify)

        self.confirm = QCheckBox("批量测试前再次确认")
        self.confirm.setChecked(bool(settings.get("confirm_before_test", True)))
        form.addRow("", self.confirm)

        self.autosave = QCheckBox("启动 Blender 退出后自动保存偏好设置快照")
        self.autosave.setChecked(bool(settings.get("prefs_autosave", True)))
        form.addRow("", self.autosave)

        layout.addLayout(form)
        layout.addWidget(muted(
            "这些参数也可以在“设置中心”里修改；这里是首页的快捷入口。"
            "自动保存只在管家启动 Blender、且 Blender 正常退出后触发。"))
        layout.addStretch(1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("ghost")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("保存")
        ok.clicked.connect(self._save)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        layout.addLayout(buttons)

    def _save(self) -> None:
        self._window.ctx.store.update_settings({
            "test_timeout": int(self.timeout.value()),
            "test_concurrency": int(self.concurrency.value()),
            "notify_on_test_finish": bool(self.notify.isChecked()),
            "confirm_before_test": bool(self.confirm.isChecked()),
            "prefs_autosave": bool(self.autosave.isChecked()),
        })
        self._window.ctx.settingsChanged.emit()
        self.accept()
