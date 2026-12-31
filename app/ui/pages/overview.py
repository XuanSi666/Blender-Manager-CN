"""首页：数据总览仪表盘 + Blender 版本启动。

五个面板展示的是当前环境的真实数据（版本、插件、快照、测试、备份），
点击面板可跳到对应功能页；右下角保留版本选择与启动。
"""
from __future__ import annotations

import math
import time
from collections import Counter
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QDialog, QFileDialog, QFormLayout, QFrame,
                               QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from app.config import APP_NAME, APP_VERSION, GITHUB_URL, common_scan_dirs
from app.context import AppContext, summarize_enabled
from app.core import addon_scan, live_bridge, prefs_backup, prefs_state
from app.core.update_check import check_latest_version
from app.models import (STATUS_ERROR, STATUS_FAILED, STATUS_LABELS, STATUS_SUCCESS,
                        AddonInfo, format_time)
from app.ui.message_box import QMessageBox
from app.ui.pages import BasePage
from app.ui.theme import BASE, THEME_LABELS
from app.ui.widgets import QComboBox, ThemedDialog, format_bytes, muted, version_chip
from app.workers.tasks import FunctionWorker

CARD_ACCENTS = ["#5ec8f2", "#a78bfa", "#4ade80", "#fbbf24", "#fb7185",
                "#38bdf8", "#e879f9", "#22d3ee", "#f59e0b", "#c084fc",
                "#34d399", "#f472b6", "#60a5fa", "#fb923c", "#a3e635"]
DATA_MODULES = {
    "versions": {"title": "版本与环境", "subtitle": "已登记的 Blender 与目录",
                 "icon": "cube", "accent": CARD_ACCENTS[0]},
    "plugins": {"title": "插件状态", "subtitle": "安装、启用与测试概况",
                "icon": "plug", "accent": CARD_ACCENTS[1]},
    "snapshots": {"title": "偏好设置快照", "subtitle": "自动保存与历史记录",
                  "icon": "camera", "accent": CARD_ACCENTS[2]},
    "tests": {"title": "加载测试", "subtitle": "当前版本的测试覆盖",
              "icon": "flask", "accent": CARD_ACCENTS[3]},
    "backups": {"title": "备份与存储", "subtitle": "备份包与设置快照占用",
                "icon": "archive", "accent": CARD_ACCENTS[4]},
    "matrix": {"title": "插件目录", "subtitle": "跨版本插件分布与兼容性汇总",
               "icon": "grid", "accent": CARD_ACCENTS[5]},
    "history": {"title": "测试历史", "subtitle": "最近测试记录与成功率",
                "icon": "clock", "accent": CARD_ACCENTS[6]},
    "bridge": {"title": "实时桥接", "subtitle": "运行中 Blender 的桥接状态",
               "icon": "link", "accent": CARD_ACCENTS[7]},
    "scan": {"title": "安装扫描", "subtitle": "扫描目录与登记版本",
             "icon": "search", "accent": CARD_ACCENTS[8]},
    "composition": {"title": "插件构成", "subtitle": "类型、分类与来源分布",
                    "icon": "palette", "accent": CARD_ACCENTS[9]},
    "storage": {"title": "存储与日志", "subtitle": "数据、备份与日志占用",
                "icon": "database", "accent": CARD_ACCENTS[10]},
    "install": {"title": "安装环境", "subtitle": "插件安装目录与默认选项",
                "icon": "download", "accent": CARD_ACCENTS[11]},
    "recent": {"title": "最近工程", "subtitle": "最近打开的 .blend，点击直接启动",
               "icon": "file", "accent": CARD_ACCENTS[12]},
    "wallpaper": {"title": "壁纸与主题", "subtitle": "视频壁纸、配色与不透明度",
                  "icon": "image", "accent": CARD_ACCENTS[13]},
    "general": {"title": "常规设置", "subtitle": "测试超时、并发与通知",
                "icon": "sliders", "accent": CARD_ACCENTS[14]},
    "about": {"title": "关于软件", "subtitle": "版本信息、GitHub 地址与开源声明",
              "icon": "info", "accent": "#8fcbff"},
}
DEFAULT_SLOTS = [{"module": key, "title": ""}
                 for key in ("versions", "plugins", "snapshots", "tests", "about")]
_ICON_CACHE: dict[tuple[str, str], QIcon] = {}


def _rgba(hex_color: str, alpha: float) -> str:
    color = QColor(hex_color)
    value = max(0, min(255, int(round(alpha * 255))))
    return f"rgba({color.red()},{color.green()},{color.blue()},{value})"


def _draw_icon(kind: str, color_text: str) -> QIcon:
    """用 QPainter 画轻量线性图标，不依赖图片或联网资源。"""
    key = (kind, color_text)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    pixmap = QPixmap(40, 40)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)
    color = QColor(color_text)
    pen = QPen(color, 3.0)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)

    if kind == "cube":
        path = QPainterPath(QPointF(20, 7))
        path.lineTo(31, 13)
        path.lineTo(31, 27)
        path.lineTo(20, 33)
        path.lineTo(9, 27)
        path.lineTo(9, 13)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(9, 13, 20, 19)
        painter.drawLine(31, 13, 20, 19)
        painter.drawLine(20, 19, 20, 33)
    elif kind == "plug":
        painter.drawRoundedRect(QRectF(14, 16, 12, 13), 3, 3)
        painter.drawLine(17, 9, 17, 16)
        painter.drawLine(23, 9, 23, 16)
        painter.drawLine(17, 29, 17, 34)
        painter.drawLine(23, 29, 23, 34)
    elif kind == "camera":
        painter.drawRoundedRect(QRectF(7, 14, 26, 17), 4, 4)
        painter.drawEllipse(QRectF(14, 18, 12, 12))
        painter.drawRoundedRect(QRectF(15, 9, 10, 5), 2, 2)
    elif kind == "flask":
        path = QPainterPath(QPointF(16, 8))
        path.lineTo(16, 17)
        path.lineTo(10, 29)
        path.quadTo(20, 34, 30, 29)
        path.lineTo(24, 17)
        path.lineTo(24, 8)
        painter.drawPath(path)
        painter.drawLine(14, 8, 26, 8)
    elif kind == "archive":
        painter.drawRoundedRect(QRectF(8, 14, 24, 17), 3, 3)
        painter.drawLine(8, 19, 32, 19)
        painter.drawRoundedRect(QRectF(16, 8, 8, 6), 2, 2)
    elif kind == "grid":
        for x in (9, 23):
            for y in (9, 23):
                painter.drawRoundedRect(QRectF(x, y, 8, 8), 2, 2)
    elif kind == "clock":
        painter.drawEllipse(QRectF(9, 9, 22, 22))
        painter.drawLine(20, 20, 20, 13)
        painter.drawLine(20, 20, 26, 20)
    elif kind == "link":
        painter.save()
        painter.translate(20, 20)
        painter.rotate(-35)
        painter.drawRoundedRect(QRectF(-13, -4, 14, 8), 4, 4)
        painter.drawRoundedRect(QRectF(-1, -4, 14, 8), 4, 4)
        painter.restore()
    elif kind == "search":
        painter.drawEllipse(QRectF(9, 9, 17, 17))
        painter.drawLine(24, 24, 32, 32)
    elif kind == "palette":
        painter.drawEllipse(QRectF(8, 8, 24, 24))
        painter.setBrush(color)
        for x, y in ((16, 16), (24, 14), (28, 21)):
            painter.drawEllipse(QPointF(x, y), 1.6, 1.6)
        painter.setBrush(Qt.NoBrush)
    elif kind == "database":
        painter.drawEllipse(QRectF(10, 8, 20, 7))
        painter.drawLine(10, 11, 10, 28)
        painter.drawLine(30, 11, 30, 28)
        for top in (16, 23):
            arc = QPainterPath()
            arc.arcMoveTo(QRectF(10, top, 20, 7), 180)
            arc.arcTo(QRectF(10, top, 20, 7), 180, 180)
            painter.drawPath(arc)
    elif kind == "download":
        painter.drawLine(20, 8, 20, 24)
        painter.drawLine(14, 18, 20, 24)
        painter.drawLine(26, 18, 20, 24)
        painter.drawLine(9, 30, 31, 30)
    elif kind == "file":
        path = QPainterPath(QPointF(11, 6))
        path.lineTo(23, 6)
        path.lineTo(29, 12)
        path.lineTo(29, 34)
        path.lineTo(11, 34)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(23, 6, 23, 12)
        painter.drawLine(23, 12, 29, 12)
        painter.drawLine(15, 20, 25, 20)
        painter.drawLine(15, 26, 25, 26)
    elif kind == "gear":
        painter.drawEllipse(QRectF(14, 14, 12, 12))
        for step in range(8):
            angle = math.radians(step * 45)
            x1, y1 = 20 + math.cos(angle) * 8, 20 + math.sin(angle) * 8
            x2, y2 = 20 + math.cos(angle) * 12, 20 + math.sin(angle) * 12
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
    elif kind == "play":
        path = QPainterPath(QPointF(15, 10))
        path.lineTo(30, 20)
        path.lineTo(15, 30)
        path.closeSubpath()
        painter.setBrush(color)
        painter.drawPath(path)
        painter.setBrush(Qt.NoBrush)
    elif kind == "image":
        painter.drawRoundedRect(QRectF(7, 9, 26, 20), 3, 3)
        painter.drawEllipse(QPointF(14, 16), 2.4, 2.4)
        painter.drawLine(11, 26, 18, 19)
        painter.drawLine(18, 19, 24, 24)
        painter.drawLine(24, 24, 30, 18)
    elif kind == "sliders":
        painter.drawLine(9, 13, 31, 13)
        painter.drawLine(9, 20, 31, 20)
        painter.drawLine(9, 27, 31, 27)
        painter.drawRoundedRect(QRectF(13, 10, 6, 6), 2, 2)
        painter.drawRoundedRect(QRectF(21, 17, 6, 6), 2, 2)
        painter.drawRoundedRect(QRectF(11, 24, 6, 6), 2, 2)
    elif kind == "info":
        painter.drawEllipse(QRectF(9, 9, 22, 22))
        painter.setBrush(color)
        painter.drawEllipse(QPointF(20, 14.5), 1.7, 1.7)
        painter.setBrush(Qt.NoBrush)
        painter.drawLine(20, 18.5, 20, 27)
    else:
        painter.drawEllipse(QRectF(14, 14, 12, 12))
    painter.end()
    icon = QIcon(pixmap)
    _ICON_CACHE[key] = icon
    return icon


def _metric_widget(value: str, caption: str, accent: str) -> QWidget:
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    number = QLabel(value)
    number.setStyleSheet(f"font-size:21pt; font-weight:750; color:{accent};")
    label = muted(caption)
    label.setStyleSheet("font-size:10pt;")
    layout.addWidget(number)
    layout.addWidget(label)
    return box


def _bar_widget(percent: float, accent: str) -> QProgressBar:
    bar = QProgressBar()
    bar.setRange(0, 100)
    bar.setValue(max(0, min(100, int(round(percent)))))
    bar.setTextVisible(False)
    bar.setFixedHeight(6)
    bar.setStyleSheet(
        f"QProgressBar {{ background:{_rgba(accent, 0.14)}; border:none; border-radius:3px; }}"
        f"QProgressBar::chunk {{ background:{accent}; border-radius:3px; }}")
    return bar


def _row_widget(label: str, value: str, color: str = "", tooltip: str = "") -> QWidget:
    box = QWidget()
    layout = QHBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    left = muted(label)
    left.setStyleSheet("font-size:10.5pt;")
    right = QLabel(value)
    right.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    right.setStyleSheet("font-size:10.5pt;" + (f" color:{color};" if color else ""))
    if tooltip:
        right.setToolTip(tooltip)
    layout.addWidget(left)
    layout.addStretch(1)
    layout.addWidget(right)
    return box


def _stat_grid(items: list[tuple[str, int, str]]) -> QWidget:
    box = QWidget()
    grid = QGridLayout(box)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(10)
    grid.setVerticalSpacing(6)
    for index, (label, value, color) in enumerate(items):
        cell = QWidget()
        cell_layout = QVBoxLayout(cell)
        cell_layout.setContentsMargins(0, 0, 0, 0)
        cell_layout.setSpacing(0)
        number = QLabel(str(value))
        number.setStyleSheet(f"font-size:14pt; font-weight:700; color:{color};")
        caption = muted(label)
        caption.setStyleSheet("font-size:10pt;")
        cell_layout.addWidget(number)
        cell_layout.addWidget(caption)
        grid.addWidget(cell, index // 2, index % 2)
    return box


def _mini_label(text: str) -> QLabel:
    label = muted("· " + text)
    label.setStyleSheet("font-size:10pt;")
    return label


class _ElidedLabel(QLabel):
    """按可用宽度省略文件名中间部分，长文件名不会把整行撑开。"""

    def __init__(self, text: str, tooltip: str = ""):
        super().__init__(text)
        self._full = text
        if tooltip:
            self.setToolTip(tooltip)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setMinimumWidth(40)

    def resizeEvent(self, event) -> None:  # noqa: N802
        width = max(40, self.width())
        self.setText(self.fontMetrics().elidedText(self._full, Qt.ElideMiddle, width))
        super().resizeEvent(event)


class _ProjectRow(QFrame):
    """最近工程列表里的一行：点击直接用对应 Blender 版本打开该文件。"""

    def __init__(self, entry: dict, accent: str, on_open):
        super().__init__()
        self._on_open = on_open
        self.setObjectName("projectRow")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet(
            "QFrame#projectRow { background: transparent; border-radius:6px; }"
            f"QFrame#projectRow:hover {{ background: {_rgba(accent, 0.13)}; }}")
        self.setToolTip(
            f"{entry['path']}\n大小：{format_bytes(entry['size'])}\n"
            f"Blender {entry.get('version_full', '未知')}\n"
            f"{entry.get('time_note', '')}：{entry.get('time_text', '—')}")
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 2, 4, 2)
        row.setSpacing(6)
        icon = QLabel()
        icon.setFixedSize(14, 14)
        icon.setPixmap(_draw_icon("file", accent).pixmap(14, 14))
        icon.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        row.addWidget(icon)
        name = _ElidedLabel(entry["name"], entry["path"])
        name.setStyleSheet("font-size:10.5pt;")
        row.addWidget(name, 1)
        size_label = muted(format_bytes(entry["size"]), wrap=False)
        size_label.setStyleSheet("font-size:10pt;")
        row.addWidget(size_label)
        if entry.get("version_text"):
            chip = version_chip(entry["version_text"], entry.get("version_color", accent),
                                tooltip=f"Blender {entry.get('version_full', '')}")
            chip.setCursor(Qt.PointingHandCursor)
            row.addWidget(chip)
        time_label = muted(entry.get("time_text", ""), wrap=False)
        time_label.setStyleSheet("font-size:10pt;")
        row.addWidget(time_label)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._on_open()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class DataCard(QFrame):
    """带主题色的数据面板；整块可点击，右上角齿轮可配置展示的数据类型。"""

    def __init__(self, on_click, on_config, on_link=None):
        super().__init__()
        self._on_click = on_click
        self._on_config = on_config
        self._on_link = on_link
        self.module_key = "versions"
        self.accent = CARD_ACCENTS[0]
        self._content: QWidget | None = None
        self.setObjectName("card")
        self.setCursor(Qt.PointingHandCursor)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 14)
        layout.setSpacing(8)

        self.accent_line = QFrame()
        self.accent_line.setFixedHeight(3)
        layout.addWidget(self.accent_line)

        header = QHBoxLayout()
        header.setSpacing(10)
        self.badge = QLabel()
        self.badge.setFixedSize(34, 34)
        self.badge.setAlignment(Qt.AlignCenter)
        header.addWidget(self.badge)
        title_box = QVBoxLayout()
        title_box.setSpacing(1)
        self.title_label = QLabel("")
        self.title_label.setStyleSheet("font-size:14pt; font-weight:650;")
        self.subtitle_label = muted("")
        self.subtitle_label.setStyleSheet("font-size:10pt;")
        title_box.addWidget(self.title_label)
        title_box.addWidget(self.subtitle_label)
        header.addLayout(title_box, 1)
        self.link_button = QPushButton()
        self.link_button.setObjectName("ghost")
        self.link_button.setFixedSize(26, 26)
        self.link_button.setIconSize(QSize(14, 14))
        self.link_button.setCursor(Qt.PointingHandCursor)
        self.link_button.setToolTip("打开相关设置页面")
        self.link_button.clicked.connect(self._emit_link)
        header.addWidget(self.link_button, 0, Qt.AlignTop)
        self.gear_button = QPushButton()
        self.gear_button.setObjectName("ghost")
        self.gear_button.setFixedSize(26, 26)
        self.gear_button.setIconSize(QSize(14, 14))
        self.gear_button.setToolTip("配置这个面板展示的数据")
        self.gear_button.clicked.connect(lambda: self._on_config(self))
        header.addWidget(self.gear_button, 0, Qt.AlignTop)
        self.arrow = QLabel("›")
        header.addWidget(self.arrow, 0, Qt.AlignTop)
        layout.addLayout(header)

        self.body = QVBoxLayout()
        self.body.setSpacing(6)
        layout.addLayout(self.body, 1)

    def _emit_link(self) -> None:
        if callable(self._on_link):
            self._on_link(self)

    def apply_style(self, module_key: str, custom_title: str = "") -> None:
        module = DATA_MODULES.get(module_key) or DATA_MODULES["versions"]
        self.module_key = module_key if module_key in DATA_MODULES else "versions"
        self.accent = module["accent"]
        self.accent_line.setStyleSheet(
            "background: qlineargradient(x1:0,y1:0,x2:1,y2:0,"
            f" stop:0 {_rgba(self.accent, 0.0)}, stop:0.18 {self.accent},"
            f" stop:0.82 {self.accent}, stop:1 {_rgba(self.accent, 0.0)});"
            "border-radius:1px;")
        self.badge.setStyleSheet(
            f"background:{_rgba(self.accent, 0.15)};"
            f"border:1px solid {_rgba(self.accent, 0.45)};border-radius:9px;")
        self.badge.setPixmap(_draw_icon(module["icon"], self.accent).pixmap(22, 22))
        self.title_label.setText((custom_title or "").strip() or module["title"])
        self.subtitle_label.setText(module["subtitle"])
        self.gear_button.setIcon(_draw_icon("gear", self.accent))
        self.gear_button.setStyleSheet(
            "QPushButton {"
            f" background:{_rgba(self.accent, 0.13)};"
            f" border:1px solid {_rgba(self.accent, 0.38)}; border-radius:13px; }}"
            "QPushButton:hover {"
            f" background:{_rgba(self.accent, 0.26)}; border-color:{self.accent}; }}")
        self.link_button.setIcon(_draw_icon("link", self.accent))
        self.link_button.setStyleSheet(
            "QPushButton {"
            f" background:{_rgba(self.accent, 0.13)};"
            f" border:1px solid {_rgba(self.accent, 0.38)}; border-radius:13px; }}"
            "QPushButton:hover {"
            f" background:{_rgba(self.accent, 0.26)}; border-color:{self.accent}; }}")
        self.link_button.setToolTip(
            "选择并打开工程文件" if self.module_key == "recent" else "打开相关设置页面")
        self.arrow.setStyleSheet(f"font-size:18pt; font-weight:600; color:{self.accent};")

    def set_content(self, builder) -> None:
        if self._content is not None:
            self.body.removeWidget(self._content)
            self._content.hide()
            self._content.deleteLater()
            self._content = None
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 1, 0, 0)
        content_layout.setSpacing(5)
        builder(content_layout)
        content_layout.addStretch(1)
        self.body.addWidget(content, 1)
        self._content = content

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._on_click(self)
        super().mouseReleaseEvent(event)


class MarqueeLabel(QLabel):
    """选中标签的描述文字：仅在文字超出宽度时从右向左循环滚动。"""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._active = False
        self._offset = 0.0
        self._hold = 0
        self._gap = 28.0
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setTextInteractionFlags(Qt.NoTextInteraction)
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)

    def set_active(self, active: bool) -> None:
        active = bool(active)
        if active == self._active and (self._timer.isActive() or not active):
            return
        self._active = active
        self._offset = 0.0
        self._hold = 24
        if active:
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        self._offset = 0.0
        self._hold = 24
        if self._active:
            self._timer.start()
        self.update()

    def _text_width(self) -> float:
        return float(self.fontMetrics().horizontalAdvance(self.text()))

    def _needs_scroll(self) -> bool:
        return self._text_width() > max(0, self.width() - 2)

    def _tick(self) -> None:
        if not self._active:
            self._timer.stop()
            return
        if not self._needs_scroll():
            # 文字放得下时停止刷新，避免选中标签常驻 30fps 重绘
            self._offset = 0.0
            self._timer.stop()
            self.update()
            return
        if self._hold > 0:
            self._hold -= 1
            return
        self._offset -= 1.0
        if self._offset < -(self._text_width() + self._gap):
            self._offset = 0.0
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._offset = 0.0
        self._hold = 24
        if self._active and not self._timer.isActive():
            self._timer.start()

    def paintEvent(self, event) -> None:  # noqa: N802
        text = self.text()
        if not text:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.setFont(self.font())
        rect = self.contentsRect()
        painter.setClipRect(rect)
        flags = Qt.AlignLeft | Qt.AlignVCenter
        if not self._active or not self._needs_scroll():
            painter.drawText(rect, flags, text)
            return
        width = self._text_width()
        cycle = width + self._gap
        y_rect = QRectF(rect)
        painter.drawText(QRectF(rect.left() + self._offset, y_rect.top(), width + 4, y_rect.height()),
                         flags, text)
        painter.drawText(QRectF(rect.left() + self._offset + cycle, y_rect.top(),
                                width + 4, y_rect.height()), flags, text)


class HomeTab(QFrame):
    """首页顶部绿色数据卡片标签：点击后下方直接显示对应二级参数。"""

    clicked = Signal(int)
    configure = Signal(int)

    def __init__(self, index: int):
        super().__init__()
        self._index = index
        self._summary = ""
        self.setObjectName("homeTab")
        self.setProperty("active", False)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(70)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(9)
        self.badge = QLabel()
        self.badge.setFixedSize(28, 28)
        self.badge.setAlignment(Qt.AlignCenter)
        self.badge.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.badge)
        text_grid = QGridLayout()
        text_grid.setContentsMargins(0, 0, 0, 0)
        text_grid.setHorizontalSpacing(6)
        text_grid.setVerticalSpacing(1)
        self.title = MarqueeLabel("")
        self.title.setObjectName("homeTabTitle")
        self.title.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.subtitle = MarqueeLabel("")
        self.subtitle.setObjectName("homeTabSub")
        self.subtitle.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        text_grid.addWidget(self.title, 0, 0)
        text_grid.addWidget(self.subtitle, 1, 0)
        text_grid.setColumnStretch(0, 1)
        self.gear_button = QPushButton()
        self.gear_button.setFixedSize(24, 24)
        self.gear_button.setIconSize(QSize(14, 14))
        self.gear_button.setCursor(Qt.PointingHandCursor)
        self.gear_button.setToolTip("配置这个面板展示的数据")
        self.gear_button.clicked.connect(lambda: self.configure.emit(self._index))
        text_grid.addWidget(self.gear_button, 0, 1, Qt.AlignRight | Qt.AlignVCenter)
        self.summary = QLabel("")
        self.summary.setObjectName("homeTabSummary")
        self.summary.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.summary.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        self.summary.setMinimumWidth(0)
        self.summary.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        text_grid.addWidget(self.summary, 1, 1, Qt.AlignRight | Qt.AlignVCenter)
        layout.addLayout(text_grid, 1)

    def apply(self, module_key: str, title: str, active: bool) -> None:
        module = DATA_MODULES.get(module_key) or DATA_MODULES["versions"]
        accent = module["accent"]
        self.setProperty("active", bool(active))
        self.style().unpolish(self)
        self.style().polish(self)
        self.badge.setPixmap(_draw_icon(module["icon"], accent).pixmap(20, 20))
        self.badge.setStyleSheet(
            f"background:{_rgba(accent, 0.16)};"
            f"border:1px solid {_rgba(accent, 0.42)};border-radius:7px;")
        self.title.setText((title or "").strip() or module["title"])
        self.title.setStyleSheet(
            f"color:{BASE['glass']['title']}; background:transparent;"
            " font-size:11.5pt; font-weight:650;")
        self.title.set_active(bool(active))
        self.subtitle.setText(module["subtitle"])
        self.subtitle.set_active(bool(active))
        self.gear_button.setIcon(_draw_icon("gear", accent))
        self.gear_button.setStyleSheet(
            "QPushButton {"
            f" background:{_rgba(accent, 0.13)};"
            f" border:1px solid {_rgba(accent, 0.38)}; border-radius:11px; }}"
            "QPushButton:hover {"
            f" background:{_rgba(accent, 0.26)}; border-color:{accent}; }}")

    def set_summary(self, text: str) -> None:
        self._summary = text
        self.summary.setText(text)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self._index)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class AddonPickerDialog(ThemedDialog):
    def __init__(self, addons: list[AddonInfo], parent=None, title: str = "选择要测试的插件",
                 preselected: list[str] | None = None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(560, 620)
        self.addons = addons
        self.preselected = {str(x) for x in (preselected or [])}
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索插件名称 / 模块 / 分类")
        self.search.textChanged.connect(self._fill)
        layout.addWidget(self.search)
        self.list = QListWidget()
        layout.addWidget(self.list, 1)
        buttons = QHBoxLayout()
        all_button = QPushButton("全选")
        all_button.setObjectName("ghost")
        all_button.clicked.connect(lambda: self._check_all(True))
        none_button = QPushButton("全不选")
        none_button.setObjectName("ghost")
        none_button.clicked.connect(lambda: self._check_all(False))
        ok = QPushButton("开始测试")
        ok.clicked.connect(self.accept)
        cancel = QPushButton("取消")
        cancel.setObjectName("ghost")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(all_button)
        buttons.addWidget(none_button)
        buttons.addStretch()
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        layout.addLayout(buttons)
        self._fill()

    def _fill(self) -> None:
        query = self.search.text().strip().lower()
        self.list.clear()
        for addon in self.addons:
            if query and query not in f"{addon.name} {addon.module} {addon.category}".lower():
                continue
            item = QListWidgetItem(f"{addon.name}   ·   {addon.type_label}   ·   {addon.version}")
            item.setData(Qt.UserRole, addon)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if addon.module in self.preselected else Qt.Unchecked)
            self.list.addItem(item)

    def _check_all(self, checked: bool) -> None:
        for index in range(self.list.count()):
            item = self.list.item(index)
            item.setCheckState(Qt.Checked if checked else Qt.Unchecked)

    def selected(self) -> list[AddonInfo]:
        result = []
        for index in range(self.list.count()):
            item = self.list.item(index)
            if item.checkState() == Qt.Checked:
                result.append(item.data(Qt.UserRole))
        return result


class HomeSlotDialog(ThemedDialog):
    """配置首页某个面板展示哪一类数据，并可自定义标题。"""

    def __init__(self, index: int, slot: dict, parent=None):
        super().__init__(parent)
        self._index = index
        self.setWindowTitle(f"配置首页面板 {index + 1}")
        self.resize(480, 250)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        form = QFormLayout()
        self.module_combo = QComboBox()
        for key, module in DATA_MODULES.items():
            self.module_combo.addItem(module["title"], key)
        position = self.module_combo.findData(slot.get("module", "versions"))
        self.module_combo.setCurrentIndex(position if position >= 0 else 0)
        form.addRow("展示数据", self.module_combo)
        self.title_edit = QLineEdit()
        self.title_edit.setText(str(slot.get("title", "")))
        form.addRow("面板标题", self.title_edit)
        layout.addLayout(form)
        self.hint = muted("")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        layout.addStretch(1)
        buttons = QHBoxLayout()
        reset = QPushButton("恢复默认")
        reset.setObjectName("ghost")
        reset.clicked.connect(self._reset)
        cancel = QPushButton("取消")
        cancel.setObjectName("ghost")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("保存")
        ok.clicked.connect(self.accept)
        buttons.addWidget(reset)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        layout.addLayout(buttons)
        self.module_combo.currentIndexChanged.connect(self._update_hint)
        self._update_hint()

    def _update_hint(self) -> None:
        key = self.module_combo.currentData()
        module = DATA_MODULES.get(key) or DATA_MODULES["versions"]
        self.hint.setText(f"这个面板会展示“{module['title']}”：{module['subtitle']}。"
                          "点击面板可进入对应功能页；标题留空时使用默认名称。")
        self.title_edit.setPlaceholderText(module["title"])

    def _reset(self) -> None:
        default = DEFAULT_SLOTS[self._index]
        position = self.module_combo.findData(default["module"])
        self.module_combo.setCurrentIndex(position if position >= 0 else 0)
        self.title_edit.clear()

    def result_slot(self) -> dict:
        return {"module": self.module_combo.currentData() or "versions",
                "title": self.title_edit.text().strip()}


class OverviewPage(BasePage):
    def __init__(self, ctx: AppContext, window):
        super().__init__(ctx, window)
        self.setObjectName("page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        canvas = QWidget()
        scroll.setWidget(canvas)
        outer.addWidget(scroll, 1)
        rows = QVBoxLayout(canvas)
        rows.setContentsMargins(2, 4, 2, 4)
        rows.setSpacing(12)

        self.slots = self._load_slots()
        self._active_index = 0
        self._update_worker: FunctionWorker | None = None
        self._latest_update: dict | None = None
        # 顶部绿色数据卡片标签栏 + 下方二级参数面板：点击标签直接在下方切换，
        # 不再跳转页面或弹出新窗口；启动入口统一由常驻版本卡片栏提供。
        rows.addWidget(self._build_tab_bar())
        self.detail_card = DataCard(lambda _card: None, self._configure_card,
                                   self._open_related)
        self.detail_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.detail_card.arrow.setVisible(False)
        self.detail_card.gear_button.setVisible(False)
        rows.addWidget(self.detail_card, 1)
        rows.setStretch(0, 0)
        rows.setStretch(1, 1)

        self._apply_slots()
        self.ctx.settingsChanged.connect(self._on_settings_changed)
        self.ctx.versionsChanged.connect(self.refresh)
        self.ctx.addonsChanged.connect(self.refresh)
        # 隐藏页在 on_show 时刷新，避免结算检测时查桥接和重建整表。
        self.ctx.testsChanged.connect(self._tests_changed)
        self.refresh()

    def _build_tab_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("homeTabBar")
        bar.setMinimumHeight(90)
        bar.setMaximumHeight(96)
        bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        bar.setStyleSheet(
            "QFrame#homeTabBar { background:rgba(25,38,56,0.55);"
            " border:1px solid rgba(255,255,255,0.12); border-radius:14px; }"
            "QFrame#homeTab { background:rgba(35,52,75,0.55);"
            " border:1px solid rgba(255,255,255,0.10); border-radius:10px; }"
            "QFrame#homeTab:hover { background:rgba(85,169,255,0.16);"
            " border:1px solid rgba(140,205,255,0.60); }"
            "QFrame#homeTab[active=\"true\"] { background:rgba(85,169,255,0.30);"
            " border:2px solid #55a9ff; }"
            "QLabel#homeTabTitle { background:transparent; }"
            "QLabel#homeTabSub { color:#8da2bc; background:transparent; font-size:8.8pt; }"
            "QLabel#homeTabSummary { color:#8fcbff; background:transparent;"
            " font-size:10pt; font-weight:600; }")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        self.tabs: list[HomeTab] = []
        for index in range(5):
            tab = HomeTab(index)
            tab.clicked.connect(self._select_tab)
            tab.configure.connect(self._configure_tab)
            layout.addWidget(tab, 1)
            self.tabs.append(tab)
        return bar

    def _select_tab(self, index: int) -> None:
        if index < 0 or index >= len(self.slots) or index == self._active_index:
            return
        self._active_index = index
        self._apply_slots()
        self.refresh()

    def _configure_tab(self, index: int) -> None:
        if index < 0 or index >= len(self.slots):
            return
        self._active_index = index
        self._apply_slots()
        self._configure_slot(index)

    def _open_related(self, card: DataCard) -> None:
        """一键跳转到当前数据面板对应的功能页 / 设置分组。"""
        module = card.module_key
        if module in ("versions", "scan"):
            self.window.switch_page(1)
        elif module in ("plugins", "composition"):
            self.window.switch_page(2)
        elif module == "install":
            self.window.switch_page(3)
        elif module in ("tests", "matrix", "history"):
            self.window.switch_page(4)
        elif module == "backups":
            self.window.switch_page(5)
        elif module == "snapshots":
            self.window.open_settings_section("prefs")
        elif module == "storage":
            self.window.open_settings_section("general")
        elif module == "bridge":
            self.window.open_settings_section("bridge")
        elif module == "wallpaper":
            self.window.open_settings_section("wallpaper")
        elif module == "general":
            self.window.open_settings_section("general")
        elif module == "recent":
            self.choose_project()
        elif module == "about":
            self.window.open_settings_section("about")

    # ---------- 面板配置 ----------
    def _load_slots(self) -> list[dict]:
        saved = self.ctx.store.settings.get("home_slots")
        slots: list[dict] = []
        if isinstance(saved, list):
            for index, item in enumerate(saved[:5]):
                if not isinstance(item, dict):
                    continue
                module = str(item.get("module", ""))
                if module not in DATA_MODULES:
                    module = DEFAULT_SLOTS[index]["module"]
                slots.append({"module": module, "title": str(item.get("title", "") or "")})
        while len(slots) < 5:
            slots.append(dict(DEFAULT_SLOTS[len(slots)]))
        return slots[:5]

    def _apply_slots(self) -> None:
        self._active_index = max(0, min(len(self.slots) - 1, self._active_index))
        for index, tab in enumerate(self.tabs):
            slot = self.slots[index]
            tab.apply(slot["module"], slot.get("title", ""),
                      index == self._active_index)
        slot = self.slots[self._active_index]
        self.detail_card.apply_style(slot["module"], slot.get("title", ""))
        self.detail_card.arrow.setVisible(False)

    def _configure_card(self, _card: DataCard) -> None:
        self._configure_slot(self._active_index)

    def _configure_slot(self, index: int) -> None:
        if index < 0 or index >= len(self.slots):
            return
        dialog = HomeSlotDialog(index, self.slots[index], self)
        if dialog.exec() != QDialog.Accepted:
            return
        self.slots[index] = dialog.result_slot()
        self.ctx.store.update_settings(
            {"home_slots": [dict(slot) for slot in self.slots]})
        self._apply_slots()
        self.refresh()

    def _on_settings_changed(self) -> None:
        slots = self._load_slots()
        if slots != self.slots:
            self.slots = slots
            self._apply_slots()
        self.refresh()

    # ---------- 数据刷新 ----------
    def refresh(self) -> None:
        versions = self.ctx.versions()
        current = self.ctx.current_version()

        # 已有扫描缓存就直接用，避免缓存过期后点首页又触发几秒钟的全量扫描
        addons = self.ctx.cached_addons(current) if current else None
        if addons is None:
            if current:
                self.ctx.request_addons(current)
            addons = []
        addons = addon_scan.installed_only(addons)
        state = self.ctx.enabled_state(current, addons) if current else None
        latest = self.ctx.latest_tests(current) if current else {}
        snapshots = (prefs_backup.list_snapshots(self.ctx.store, current.exe)
                     if current else [])
        backups = sorted(self.ctx.store.backups,
                         key=lambda item: float(getattr(item, "created_at", 0) or 0),
                         reverse=True)
        needs_tests = any(slot["module"] in ("matrix", "history") for slot in self.slots)
        all_tests = list(self.ctx.store.tests) if needs_tests else []
        recent = (self._recent_projects()
                  if any(slot["module"] == "recent" for slot in self.slots) else [])
        bridge_info = self._bridge_info(current) if any(
            slot["module"] == "bridge" for slot in self.slots) else None
        storage_info = self._storage_info(snapshots, backups) if any(
            slot["module"] == "storage" for slot in self.slots) else None

        # 顶部标签显示各自的数量摘要；只有选中的标签才在下方生成二级参数
        for tab, slot in zip(self.tabs, self.slots):
            tab.set_summary(self._slot_summary(
                slot["module"], versions, addons, snapshots, latest,
                backups, all_tests, recent))
        card = self.detail_card
        module = self.slots[self._active_index]["module"]
        if module == "versions":
            self._fill_version_card(card, versions, current, addons)
        elif module == "plugins":
            self._fill_plugin_card(card, addons, state, latest)
        elif module == "snapshots":
            self._fill_snapshot_card(card, snapshots)
        elif module == "tests":
            self._fill_test_card(card, addons, latest)
        elif module == "backups":
            self._fill_backup_card(card, backups, snapshots, versions, current)
        elif module == "matrix":
            self._fill_matrix_card(card, all_tests)
        elif module == "history":
            self._fill_history_card(card, all_tests)
        elif module == "bridge":
            self._fill_bridge_card(card, current, bridge_info)
        elif module == "scan":
            self._fill_scan_card(card, versions, current)
        elif module == "composition":
            self._fill_composition_card(card, addons)
        elif module == "storage":
            self._fill_storage_card(card, storage_info)
        elif module == "install":
            self._fill_install_card(card, current)
        elif module == "recent":
            self._fill_recent_card(card, recent)
        elif module == "wallpaper":
            self._fill_wallpaper_card(card)
        elif module == "general":
            self._fill_general_card(card)
        elif module == "about":
            self._fill_about_card(card)

    @staticmethod
    def _slot_summary(module: str, versions, addons, snapshots, latest,
                      backups, all_tests, recent) -> str:
        if module == "versions":
            return f"{len(versions)} 个版本"
        if module in ("plugins", "composition"):
            return f"{len(addons)} 个插件"
        if module in ("snapshots", "storage"):
            return f"{len(snapshots)} 份快照"
        if module == "tests":
            return f"{len(latest)} 项测试"
        if module == "backups":
            return f"{len(backups)} 个备份"
        if module in ("matrix", "history"):
            return f"{len(all_tests)} 条记录"
        if module == "recent":
            return f"{len(recent)} 个工程"
        if module == "bridge":
            return "实时状态"
        if module == "scan":
            return f"{len(versions)} 个版本"
        if module == "install":
            return "安装环境"
        if module == "wallpaper":
            return "外观设置"
        if module == "about":
            return f"V{APP_VERSION}"
        return "常规参数"

    def _fill_version_card(self, card: DataCard, versions, current,
                           addons: list[AddonInfo]) -> None:
        accent = card.accent

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(str(len(versions)), "已登记 Blender 版本", accent))
            current_text = f"Blender {current.version}" if current else "未选择"
            exe = current.exe if current else ""
            layout.addWidget(_row_widget("当前版本", current_text, accent, exe))
            if current:
                addons_dir = current.addons_dir or current.extensions_dir
                exists = bool(addons_dir) and Path(addons_dir).exists()
                layout.addWidget(_row_widget(
                    "插件目录", "已识别" if exists else "未找到",
                    "#4ade80" if exists else "#fbbf24", str(addons_dir or "")))
                prefs = prefs_state.prefs_file(current)
                layout.addWidget(_row_widget(
                    "偏好文件", "已生成" if prefs else "未生成",
                    "#4ade80" if prefs else "#fbbf24", str(prefs or "")))
            else:
                layout.addWidget(_row_widget("插件目录", "—"))
                layout.addWidget(_row_widget("偏好文件", "—"))
            others = [version for version in versions if not current or version.exe != current.exe]
            for version in others[:1]:
                layout.addWidget(_mini_label(f"其他版本：{version.version}"))

        card.set_content(build)

    def _fill_plugin_card(self, card: DataCard, addons: list[AddonInfo], state,
                          latest: dict) -> None:
        accent = card.accent
        enabled = disabled = unknown = 0
        if state is not None:
            enabled, disabled, unknown = summarize_enabled(addons, state)
        known = enabled + disabled
        percent = (enabled / known * 100) if known else 0

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(str(len(addons)), "当前版本插件", accent))
            layout.addWidget(_bar_widget(percent, accent))
            layout.addWidget(_stat_grid([
                ("已启用", enabled, "#4ade80"),
                ("已禁用", disabled, "#94a3b8"),
                ("状态未知", unknown, "#fbbf24"),
                ("已测试", len(latest), accent),
            ]))
            if state is None:
                source = "—"
            elif state.status == prefs_state.OK:
                source = "userpref.blend"
            elif state.status == prefs_state.MISSING:
                source = "未生成"
            elif state.status == prefs_state.COMPRESSED:
                source = "压缩格式"
            else:
                source = "不可读"
            layout.addWidget(_row_widget("启用状态来源", source))

        card.set_content(build)

    def _fill_snapshot_card(self, card: DataCard, snapshots: list[dict]) -> None:
        accent = card.accent
        settings = self.ctx.store.settings
        latest_time = (format_time(float(snapshots[0].get("created_at", 0) or 0))
                       if snapshots else "尚无")
        total_size = sum(int(item.get("size_bytes", 0) or 0) for item in snapshots)
        auto_save = "开启" if settings.get("prefs_autosave", True) else "关闭"

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(str(len(snapshots)), "偏好设置快照", accent))
            layout.addWidget(_row_widget("最近保存", latest_time))
            layout.addWidget(_row_widget("自动保存", auto_save,
                                         "#4ade80" if auto_save == "开启" else "#94a3b8"))
            layout.addWidget(_row_widget("保留份数", f"{settings.get('prefs_keep', 10)} 份/版本"))
            layout.addWidget(_row_widget("设置快照占用", format_bytes(total_size)))
            for record in snapshots[:1]:
                created = format_time(float(record.get("created_at", 0) or 0))
                size = format_bytes(int(record.get("size_bytes", 0) or 0))
                tag = "永久" if record.get("permanent") else "普通"
                layout.addWidget(_mini_label(f"最近一份：{created} · {size} · {tag}"))

        card.set_content(build)

    def _fill_test_card(self, card: DataCard, addons: list[AddonInfo],
                        latest: dict) -> None:
        accent = card.accent
        success = failed = errors = 0
        last_time = 0.0
        for result in latest.values():
            last_time = max(last_time, float(getattr(result, "tested_at", 0) or 0))
            if result.status == STATUS_SUCCESS:
                success += 1
            elif result.status == STATUS_FAILED:
                failed += 1
            elif result.status == STATUS_ERROR:
                errors += 1
        untested = max(0, len(addons) - len(latest))
        coverage = (len(latest) / len(addons) * 100) if addons else 0

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(f"{round(coverage)}%", "插件测试覆盖率", accent))
            layout.addWidget(_bar_widget(coverage, accent))
            layout.addWidget(_stat_grid([
                ("成功", success, "#4ade80"),
                ("失败", failed, "#fb7185"),
                ("异常", errors, "#f59e0b"),
                ("未测试", untested, "#94a3b8"),
            ]))
            layout.addWidget(_row_widget(
                "最近测试", format_time(last_time) if last_time else "尚无记录"))

        card.set_content(build)

    def _fill_backup_card(self, card: DataCard, backups: list,
                          snapshots: list[dict], versions: list, current) -> None:
        accent = card.accent
        backup_size = sum(int(getattr(item, "size_bytes", 0) or 0) for item in backups)
        snapshot_size = sum(int(item.get("size_bytes", 0) or 0) for item in snapshots)
        last_time = (format_time(backups[0].created_at) if backups else "尚无")
        migrate_targets = max(0, len(versions) - (1 if current else 0))

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(str(len(backups)), "插件备份包", accent))
            layout.addWidget(_row_widget("备份总大小", format_bytes(backup_size)))
            layout.addWidget(_row_widget("设置快照占用", format_bytes(snapshot_size)))
            layout.addWidget(_row_widget("最近备份", last_time))
            layout.addWidget(_row_widget("可迁移目标", f"{migrate_targets} 个版本"))
            for record in backups[:1]:
                name = record.addon_name or record.module
                size = format_bytes(int(getattr(record, "size_bytes", 0) or 0))
                layout.addWidget(_mini_label(f"最近一份：{name} · {size}"))

        card.set_content(build)

    def _fill_matrix_card(self, card: DataCard, tests: list) -> None:
        accent = card.accent
        latest: dict[tuple[str, str], object] = {}
        for result in tests:
            key = (result.module, result.blender_version)
            previous = latest.get(key)
            if previous is None or float(result.tested_at) > float(previous.tested_at):
                latest[key] = result
        records = list(latest.values())
        success = failed = errors = 0
        by_version: Counter = Counter()
        covered: set[str] = set()
        last_time = 0.0
        for result in records:
            covered.add(result.blender_version)
            last_time = max(last_time, float(getattr(result, "tested_at", 0) or 0))
            if result.status == STATUS_SUCCESS:
                success += 1
                by_version[result.blender_version] += 1
            elif result.status == STATUS_FAILED:
                failed += 1
            elif result.status == STATUS_ERROR:
                errors += 1
        tested = len(records)
        rate = success / tested * 100 if tested else 0
        best = by_version.most_common(1)
        best_text = f"{best[0][0]} · {best[0][1]} 次成功" if best else "尚无成功记录"

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(str(success), "加载成功组合", accent))
            layout.addWidget(_bar_widget(rate, accent))
            layout.addWidget(_stat_grid([
                ("失败", failed, "#fb7185"),
                ("异常", errors, "#f59e0b"),
                ("覆盖版本", len(covered), "#5ec8f2"),
                ("已测试组合", tested, accent),
            ]))
            layout.addWidget(_row_widget("成功率", f"{round(rate)}%"))
            layout.addWidget(_row_widget("最佳版本", best_text))
            layout.addWidget(_row_widget(
                "最近测试", format_time(last_time) if last_time else "尚无记录"))

        card.set_content(build)

    def _fill_history_card(self, card: DataCard, tests: list) -> None:
        accent = card.accent
        records = sorted(tests, key=lambda t: float(getattr(t, "tested_at", 0) or 0),
                         reverse=True)[:200]
        success = sum(1 for t in records if t.status == STATUS_SUCCESS)
        failed = sum(1 for t in records if t.status == STATUS_FAILED)
        errors = sum(1 for t in records if t.status == STATUS_ERROR)
        total = len(records)
        rate = success / total * 100 if total else 0
        last = records[0] if records else None

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(f"{round(rate)}%", "最近测试成功率", accent))
            layout.addWidget(_bar_widget(rate, accent))
            layout.addWidget(_stat_grid([
                ("成功", success, "#4ade80"),
                ("失败", failed, "#fb7185"),
                ("异常", errors, "#f59e0b"),
                ("记录数", total, accent),
            ]))
            layout.addWidget(_row_widget(
                "最近测试", format_time(last.tested_at) if last else "尚无记录"))
            if last:
                label = STATUS_LABELS.get(last.status, last.status)
                layout.addWidget(_mini_label(f"{last.addon_name} · {label}"))
            else:
                layout.addWidget(_mini_label("还没有测试记录"))

        card.set_content(build)

    def _bridge_info(self, current) -> dict:
        if current is None:
            return {"installed": False, "running": False, "count": 0,
                    "port": "", "pid": "", "target": ""}
        try:
            installed = live_bridge.installed(current)
            running = live_bridge.is_running(current)
            instances = live_bridge.alive_instances(current) if running else []
        except Exception:
            installed = running = False
            instances = []
        first = instances[0] if instances else {}
        return {"installed": installed, "running": running,
                "count": len(instances), "port": str(first.get("port") or ""),
                "pid": str(first.get("pid") or ""),
                "target": str(live_bridge.startup_dir(current) or "")}

    def _fill_bridge_card(self, card: DataCard, current, info: dict) -> None:
        accent = card.accent
        count = int(info.get("count", 0))
        running = bool(info.get("running"))
        installed = bool(info.get("installed"))

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(str(count), "活跃桥接实例", accent))
            layout.addWidget(_row_widget(
                "Blender 进程", "运行中" if running else "未运行",
                "#4ade80" if running else "#94a3b8"))
            layout.addWidget(_row_widget(
                "桥接文件", "已安装" if installed else "未安装",
                "#4ade80" if installed else "#fbbf24", info.get("target", "")))
            layout.addWidget(_row_widget("监听端口", info.get("port") or "—"))
            if not installed:
                layout.addWidget(_mini_label("启动 Blender 后可自动安装桥接"))
            else:
                layout.addWidget(_mini_label(f"当前版本 {current.version if current else '未选择'}"))

        card.set_content(build)

    def _fill_scan_card(self, card: DataCard, versions: list, current) -> None:
        accent = card.accent
        settings = self.ctx.store.settings
        scan_dirs = [str(x) for x in settings.get("scan_dirs", []) if x]
        accessible = sum(1 for path in scan_dirs if Path(path).is_dir())
        common = common_scan_dirs()

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(str(len(scan_dirs)), "自定义扫描目录", accent))
            layout.addWidget(_stat_grid([
                ("可访问", accessible, "#4ade80"),
                ("常见候选", len(common), accent),
                ("已登记版本", len(versions), "#5ec8f2"),
                ("当前版本", 1 if current else 0, "#94a3b8"),
            ]))
            for path in scan_dirs[:2]:
                layout.addWidget(_mini_label(Path(path).name or path))
            if not scan_dirs:
                layout.addWidget(_mini_label("未配置时使用系统常见安装位置"))

        card.set_content(build)

    def _fill_composition_card(self, card: DataCard, addons: list[AddonInfo]) -> None:
        accent = card.accent
        legacy = sum(1 for addon in addons if addon.kind == "legacy")
        extension = sum(1 for addon in addons if addon.kind == "extension")
        categories = Counter(addon.category or "未分类" for addon in addons)
        sources = Counter(addon.source or "未声明" for addon in addons)
        top_category = categories.most_common(1)
        percent = (extension / len(addons) * 100) if addons else 0

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(str(len(addons)), "当前版本插件", accent))
            layout.addWidget(_bar_widget(percent, accent))
            layout.addWidget(_stat_grid([
                ("传统插件", legacy, "#5ec8f2"),
                ("扩展插件", extension, "#a78bfa"),
                ("分类数量", len(categories), "#4ade80"),
                ("来源数量", len(sources), "#fbbf24"),
            ]))
            layout.addWidget(_row_widget(
                "最多分类", f"{top_category[0][0]} · {top_category[0][1]}" if top_category else "—"))

        card.set_content(build)

    def _storage_info(self, snapshots: list[dict], backups: list) -> dict:
        settings = self.ctx.store.settings
        db_path = Path(self.ctx.store.path)
        try:
            db_size = db_path.stat().st_size
        except Exception:
            db_size = 0
        snapshot_size = sum(int(item.get("size_bytes", 0) or 0) for item in snapshots)
        backup_size = sum(int(getattr(item, "size_bytes", 0) or 0) for item in backups)
        log_dir = Path(str(settings.get("log_dir") or ""))
        log_size = 0
        try:
            for file in log_dir.iterdir():
                if file.is_file():
                    log_size += file.stat().st_size
        except Exception:
            pass
        return {"db": db_size, "snapshots": snapshot_size, "backups": backup_size,
                "logs": log_size, "data_dir": str(db_path.parent), "log_dir": str(log_dir)}

    def _fill_storage_card(self, card: DataCard, info: dict) -> None:
        accent = card.accent
        total = info["db"] + info["snapshots"] + info["backups"] + info["logs"]

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(format_bytes(total), "数据与备份合计", accent))
            layout.addWidget(_row_widget("数据库", format_bytes(info["db"])))
            layout.addWidget(_row_widget("偏好设置快照", format_bytes(info["snapshots"])))
            layout.addWidget(_row_widget("插件备份", format_bytes(info["backups"])))
            layout.addWidget(_row_widget("日志文件", format_bytes(info["logs"])))
            layout.addWidget(_mini_label(f"数据目录：{Path(info['data_dir']).name or info['data_dir']}"))

        card.set_content(build)

    def _fill_install_card(self, card: DataCard, current) -> None:
        accent = card.accent
        settings = self.ctx.store.settings
        mode_labels = {"auto": "自动判断", "legacy": "传统插件目录",
                       "extension": "Extensions 目录"}
        mode = mode_labels.get(str(settings.get("default_install_mode", "auto")), "自动判断")
        legacy_dir = str(getattr(current, "addons_dir", "") or "") if current else ""
        extension_dir = str(getattr(current, "extensions_dir", "") or "") if current else ""
        legacy_ok = bool(legacy_dir) and Path(legacy_dir).is_dir()
        extension_ok = bool(extension_dir) and Path(extension_dir).is_dir()
        roots = int(legacy_ok) + int(extension_ok)

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(str(roots), "可写插件目录", accent))
            layout.addWidget(_row_widget("默认模式", mode))
            layout.addWidget(_row_widget(
                "传统插件目录", "已识别" if legacy_ok else "未找到",
                "#4ade80" if legacy_ok else "#fbbf24", legacy_dir))
            layout.addWidget(_row_widget(
                "扩展插件目录", "已识别" if extension_ok else "未找到",
                "#4ade80" if extension_ok else "#fbbf24", extension_dir))
            layout.addWidget(_mini_label(
                f"当前版本：{current.version if current else '未选择'}"))

        card.set_content(build)

    def _tests_changed(self):
        if self.isVisible():
            self.refresh()

    def on_show(self) -> None:
        self.refresh()

    # ---------- 最近工程 ----------
    def _recent_projects(self, limit: int = 5) -> list[dict]:
        """读取各版本 config/recent-files.txt，结合管家记录的打开时间。"""
        versions = self.ctx.versions()
        version_by_exe = {version.exe.lower(): version for version in versions}
        color_by_exe = {
            version.exe.lower(): CARD_ACCENTS[index % len(CARD_ACCENTS)]
            for index, version in enumerate(versions)
        }
        entries: list[dict] = []
        seen: set[str] = set()

        def add(path_text: str, version, stamp: float, note: str) -> bool:
            path = Path(str(path_text or ""))
            try:
                if not path.is_file():
                    return False
                size = path.stat().st_size
            except OSError:
                return False
            key = str(path).lower()
            if key in seen:
                return False
            seen.add(key)
            entries.append({
                "path": str(path),
                "name": path.name,
                "size": size,
                "exe": version.exe if version else "",
                "version_text": version.short_version if version else "",
                "version_full": version.version if version else "",
                "version_color": (color_by_exe.get(version.exe.lower(), CARD_ACCENTS[0])
                                  if version else CARD_ACCENTS[0]),
                "time_text": format_time(stamp)[5:16] if stamp else "",
                "time_note": note,
            })
            return True

        # 管家启动过的工程有准确打开时间，优先生效（最多占 3 行）
        saved = self.ctx.store.settings.get("recent_projects")
        if isinstance(saved, list):
            count = 0
            for item in saved:
                if count >= min(3, limit):
                    break
                if not isinstance(item, dict):
                    continue
                version = version_by_exe.get(str(item.get("exe", "")).lower())
                if add(str(item.get("path", "")), version,
                       float(item.get("opened_at") or 0), "管家打开时间"):
                    count += 1

        if len(entries) < limit:
            # 其余用 Blender 自己的最近文件列表：同一版本内越靠前越新
            scanned: list[tuple[float, Path, object]] = []
            for version in sorted(versions, key=self._config_stamp, reverse=True):
                stamp = self._config_stamp(version)
                for index, raw in enumerate(self._recent_lines(version)):
                    scanned.append((stamp - index * 0.001, Path(raw), version))
            scanned.sort(key=lambda item: item[0], reverse=True)
            for _score, path, version in scanned:
                if len(entries) >= limit:
                    break
                try:
                    if not path.is_file():
                        continue
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                add(str(path), version, mtime, "工程最后修改")
        return entries[:limit]

    @staticmethod
    def _recent_lines(version) -> list[str]:
        config_dir = str(getattr(version, "config_dir", "") or "")
        if not config_dir:
            return []
        path = Path(config_dir) / "recent-files.txt"
        try:
            if not path.is_file():
                return []
            lines = path.read_text("utf-8", errors="ignore").splitlines()
        except OSError:
            return []
        return [line.strip() for line in lines[:6] if line.strip()]

    @staticmethod
    def _config_stamp(version) -> float:
        config_dir = str(getattr(version, "config_dir", "") or "")
        if not config_dir:
            return 0.0
        try:
            return (Path(config_dir) / "recent-files.txt").stat().st_mtime
        except OSError:
            return 0.0

    def _fill_recent_card(self, card: DataCard, entries: list[dict]) -> None:
        accent = card.accent

        def build(layout: QVBoxLayout) -> None:
            if not entries:
                layout.addWidget(muted(
                    "还没有最近打开的工程。点击这里选择一个 .blend 文件，用对应版本启动。", True))
                return
            for entry in entries:
                layout.addWidget(_ProjectRow(
                    entry, accent,
                    lambda e=entry: self._launch_project(e["path"], e.get("exe", ""))))
            layout.addWidget(_mini_label("点击文件直接启动，退出后自动保存偏好设置快照"))

        card.set_content(build)

    def _fill_wallpaper_card(self, card: DataCard) -> None:
        accent = card.accent
        settings = self.ctx.store.settings
        theme_label = THEME_LABELS.get("glass", "深空玻璃")
        edge_highlight = int(settings.get("edge_highlight", 60) or 0)
        engine = getattr(self.window, "wallpaper", None)
        active = engine is not None and engine.is_active()

        def build(layout: QVBoxLayout) -> None:
            if active:
                thumb = engine.thumbnail(QSize(220, 96))
                if not thumb.isNull():
                    label = QLabel()
                    label.setPixmap(thumb)
                    label.setFixedHeight(96)
                    label.setAlignment(Qt.AlignCenter)
                    label.setStyleSheet(
                        "border-radius:8px;")
                    layout.addWidget(label)
                kind = {"video": "视频", "gif": "动图", "image": "图片"}.get(
                    engine.kind(), engine.kind())
                layout.addWidget(_row_widget("当前壁纸", f"{kind} · {Path(engine.path()).name}",
                                             accent, str(engine.path())))
            else:
                layout.addWidget(muted("尚未设置壁纸。点击这里选择本地视频或图片铺满背景。", True))
            layout.addWidget(_stat_grid([
                ("界面主题", theme_label, accent),
                ("边缘高光", f"{edge_highlight}%", "#5ec8f2"),
                ("暗化强度", f"{int(settings.get('wallpaper_darkness', 35))}",
                 "#fbbf24"),
                ("背景虚化", f"{int(settings.get('wallpaper_blur', 0) or 0)}", "#a78bfa"),
            ]))
            layout.addWidget(_mini_label("点击更换壁纸 / 调整暗化与虚化"))

        card.set_content(build)

    def _fill_general_card(self, card: DataCard) -> None:
        accent = card.accent
        settings = self.ctx.store.settings
        timeout = int(settings.get("test_timeout", 120) or 120)
        concurrency = int(settings.get("test_concurrency", 2) or 2)
        notify = bool(settings.get("notify_on_test_finish", True))
        autosave = bool(settings.get("prefs_autosave", True))

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(f"{timeout}", "单个测试超时（秒）", accent))
            layout.addWidget(_stat_grid([
                ("并发测试", concurrency, "#5ec8f2"),
                ("完成通知", "开" if notify else "关",
                 "#4ade80" if notify else "#94a3b8"),
                ("自动保存", "开" if autosave else "关",
                 "#4ade80" if autosave else "#94a3b8"),
                ("测试前确认", "开" if bool(settings.get("confirm_before_test", True))
                 else "关", accent),
            ]))
            layout.addWidget(_mini_label("点击修改超时、并发与通知等常规参数"))

        card.set_content(build)

    def _fill_about_card(self, card: DataCard) -> None:
        accent = card.accent

        def build(layout: QVBoxLayout) -> None:
            layout.addWidget(_metric_widget(f"V{APP_VERSION}", "当前版本", accent))
            layout.addWidget(_row_widget("软件名称", APP_NAME, "",
                                         "AI 编程 · 开源分享 · 禁止商业使用"))
            link = QLabel(
                f'<a href="{GITHUB_URL}" style="color:{accent};'
                f' text-decoration:none;">{GITHUB_URL}</a>')
            link.setTextFormat(Qt.RichText)
            link.setOpenExternalLinks(True)
            link.setToolTip("在浏览器中打开 GitHub 项目主页")
            layout.addWidget(link)
            layout.addWidget(muted(
                "本软件由 AI 编程完成，开源分享仅供学习交流，禁止任何形式的商业行为。"
                "版本更新与问题反馈请前往 GitHub。"))
            update_row = QHBoxLayout()
            self.home_update_button = QPushButton("检查更新")
            self.home_update_button.clicked.connect(self._check_update_from_card)
            update_row.addWidget(self.home_update_button)
            self.home_update_status = QLabel()
            self.home_update_status.setWordWrap(True)
            update_row.addWidget(self.home_update_status, 1)
            layout.addLayout(update_row)

            latest = self._latest_update
            if latest and latest.get("newer"):
                self._set_home_update_status(
                    f"发现新版本 {latest.get('tag')}，点击前往 GitHub 下载",
                    str(latest.get("url") or GITHUB_URL))
            elif latest and latest.get("tag"):
                self._set_home_update_status(f"已是最新版本（{latest.get('tag')}）")
            else:
                self._set_home_update_status("点击“检查更新”查询 GitHub 上的最新版本")

        card.set_content(build)

    def _set_home_update_status(self, text: str, url: str = "") -> None:
        label = getattr(self, "home_update_status", None)
        if label is None:
            return
        colors = BASE["glass"]
        if url:
            label.setText(
                f'<a href="{url}" style="color:{colors["accent_text"]};'
                f' text-decoration:none;">{text}</a>')
            label.setTextFormat(Qt.RichText)
            label.setOpenExternalLinks(True)
            label.setCursor(Qt.PointingHandCursor)
        else:
            label.setText(text)
            label.setTextFormat(Qt.PlainText)
            label.setOpenExternalLinks(False)
            label.setCursor(Qt.ArrowCursor)
        label.setStyleSheet(f"color:{colors['muted']}; background:transparent;")

    def _check_update_from_card(self) -> None:
        if self._update_worker is not None and self._update_worker.isRunning():
            return
        button = getattr(self, "home_update_button", None)
        if button is not None:
            button.setEnabled(False)
        self._set_home_update_status("正在检查 GitHub 更新…")
        worker = FunctionWorker(check_latest_version)
        worker.done.connect(self._on_home_update_checked)
        worker.failed.connect(self._on_home_update_failed)
        worker.finished.connect(self._on_home_update_finished)
        self._update_worker = worker
        worker.start()

    def _on_home_update_finished(self) -> None:
        self._update_worker = None
        button = getattr(self, "home_update_button", None)
        if button is not None:
            button.setEnabled(True)

    def _on_home_update_checked(self, result: dict) -> None:
        result = result or {}
        if not result.get("ok"):
            message = str(result.get("message") or "检查更新失败")
            self._set_home_update_status(message)
            self.ctx.statusMessage.emit("检查更新失败：" + message)
            return
        tag = str(result.get("tag") or "")
        if not tag:
            self._set_home_update_status("GitHub 上暂无发布版本，当前已是最新开发版")
            return
        if result.get("newer"):
            self._latest_update = result
            self._set_home_update_status(
                f"发现新版本 {tag}，点击前往 GitHub 下载",
                str(result.get("url") or GITHUB_URL))
            self.ctx.statusMessage.emit(f"发现新版本 {tag}，可前往 GitHub 更新")
        else:
            self._latest_update = None
            self._set_home_update_status(f"已是最新版本（{tag}）")

    def _on_home_update_failed(self, message: str, _trace: str = "") -> None:
        self._set_home_update_status("检查更新失败：" + message)
        self.ctx.statusMessage.emit("检查更新失败：" + message)

    def choose_project(self) -> None:
        """选择一个 .blend 工程并用当前版本启动。"""
        start = str(Path.home())
        saved = self.ctx.store.settings.get("recent_projects")
        if isinstance(saved, list) and saved and isinstance(saved[0], dict):
            first = str(saved[0].get("path", "") or "")
            if first:
                start = str(Path(first).parent)
        path, _filter = QFileDialog.getOpenFileName(
            self, "选择要打开的 Blender 工程", start, "Blender 工程 (*.blend)")
        if path:
            self._launch_project(path)

    def _launch_project(self, path: str, exe: str = "") -> None:
        """用工程文件启动 Blender，并纳入会话跟踪，退出后自动保存快照。"""
        project = Path(str(path or ""))
        if not project.is_file():
            QMessageBox.warning(self, "工程不存在", f"没有找到工程文件：\n{path}")
            return
        versions = self.ctx.versions()
        version = next((v for v in versions
                        if v.exe.lower() == str(exe or "").lower()), None)
        if version is None:
            version = self.ctx.current_version()
        if version is None:
            QMessageBox.information(self, "没有 Blender", "请先在“Blender 版本”页添加版本。")
            return
        if not Path(version.exe).exists():
            QMessageBox.warning(self, "启动失败", f"可执行文件不存在：\n{version.exe}")
            return
        current = self.ctx.current_version()
        if current is None or current.exe.lower() != version.exe.lower():
            self.ctx.set_current_version(version.exe)
            self.window.sync_version_combo()
        try:
            self.window.session_watcher.launch(version, str(project))
            self._remember_project(project, version)
            self.ctx.statusMessage.emit(
                f"已用 Blender {version.version} 打开 {project.name}"
                "（退出后自动检查并保存偏好设置）")
            self.refresh()
        except Exception as exc:
            QMessageBox.critical(self, "启动失败", str(exc))

    def _remember_project(self, project: Path, version) -> None:
        items = self.ctx.store.settings.get("recent_projects")
        items = ([dict(item) for item in items if isinstance(item, dict)]
                 if isinstance(items, list) else [])
        target = str(project).lower()
        items = [item for item in items if str(item.get("path", "")).lower() != target]
        items.insert(0, {"path": str(project), "exe": version.exe,
                         "version": version.version, "opened_at": time.time()})
        self.ctx.store.update_settings({"recent_projects": items[:20]})
