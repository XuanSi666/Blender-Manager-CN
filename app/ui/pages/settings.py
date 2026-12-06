"""设置中心：扫描目录、备份/日志目录、测试参数、主题、数据库位置。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QFileDialog,
                               QFormLayout, QFrame, QGridLayout, QGroupBox,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QPushButton, QScrollArea, QSlider,
                               QSpinBox, QStackedWidget, QVBoxLayout, QWidget)

from app.config import (APP_NAME, APP_VERSION, GITHUB_URL, default_settings)
from app.context import AppContext
from app.core import live_bridge, prefs_backup
from app.core.addon_scan import scan_root_quick
from app.core.update_check import check_latest_version
from app.ui.message_box import QMessageBox
from app.ui.pages import BasePage
from app.ui.personalize_dialog import IconDialog, WallpaperDialog
from app.ui.theme import BASE
from app.ui.widgets import (QComboBox, SectionTitle, enable_rounded_clip, muted,
                            open_path, set_version_chip_radius, version_chip)
from app.workers.tasks import FunctionWorker


class ThemePreview(QFrame):
    """设置中心里的迷你界面预览。

    预览只使用局部样式表，不会影响全局；确认满意后再点“保存设置”。
    """

    def __init__(self):
        super().__init__()
        self._background = QPixmap()
        self._opacity = 72
        self.setObjectName("themePreview")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self._canvas: QWidget | None = None
        self.set_theme("glass")

    def set_background(self, pixmap: QPixmap) -> None:
        self._background = pixmap
        if self._canvas is not None:
            self._canvas.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        if self._background.isNull():
            painter.fillRect(self.rect(), QColor("#1d3557"))
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QPen(QColor(120, 205, 230, 150), 3))
            painter.drawEllipse(self.width() // 2 - 65, 24, 155, 155)
            painter.setPen(QPen(QColor(250, 174, 138, 190), 4))
            painter.drawLine(12, 150, self.width() - 14, 34)
            return
        scaled = self._background.scaled(self.size(), Qt.KeepAspectRatioByExpanding,
                                         Qt.SmoothTransformation)
        painter.drawPixmap((self.width() - scaled.width()) // 2,
                           (self.height() - scaled.height()) // 2, scaled)

    def set_theme(self, theme: str, opacity: int = 72, liquid: bool = True,
                  custom_bg: str | None = None,
                  custom_border: str | None = None,
                  card_radius: int = 12, input_radius: int = 8,
                  dropdown_radius: int = 10, edge_highlight: int = 60,
                  border_opacity: int = 55, chip_radius: int = 8) -> None:
        self._opacity = max(0, min(100, int(opacity)))
        if self._canvas is not None:
            self._canvas.setParent(None)
            self._canvas.deleteLater()
        self._canvas = self._build(theme, opacity, liquid, custom_bg, custom_border,
                                   card_radius, input_radius, dropdown_radius,
                                   edge_highlight, border_opacity, chip_radius)
        self._layout.addWidget(self._canvas)

    def _build(self, theme: str, opacity: int = 72, liquid: bool = True,
               custom_bg: str | None = None,
               custom_border: str | None = None,
               card_radius: int = 12, input_radius: int = 8,
               dropdown_radius: int = 10, edge_highlight: int = 60,
               border_opacity: int = 55, chip_radius: int = 8) -> QWidget:
        c = BASE["glass"]
        cr = max(0, min(24, int(card_radius)))
        ir = max(0, min(20, int(input_radius)))
        dr = max(0, min(20, int(dropdown_radius)))
        chip_r = max(0, min(24, int(chip_radius)))
        eh = max(0.0, min(1.0, int(edge_highlight) / 100.0))
        ba = max(0.0, min(1.0, int(border_opacity) / 100.0))
        light_alpha = round(0.12 + 0.55 * eh, 3)
        soft_alpha = round(0.04 + 0.26 * ba, 3)
        a = max(0.0, min(1.0, int(opacity) / 100.0))
        alpha = round(a * 255)
        bg = f"rgba(16,27,45,{alpha})"
        side = f"rgba(21,31,48,{alpha})"
        card = f"rgba(35,52,75,{alpha})"
        input_bg = f"rgba(12,21,35,{round(alpha * 0.55)})"
        table_bg = f"rgba(17,28,44,{round(alpha * 0.82)})"
        table_alt = f"rgba(21,34,54,{round(alpha * 0.82)})"
        row_hover = "rgba(85,169,255,0.12)"
        btn = "qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #3c8bda, stop:1 #2a6dbb)"
        ghost = "rgba(255,255,255,0.04)"
        ghost_line = "rgba(255,255,255,0.16)"
        if custom_bg and QColor(custom_bg).isValid():
            color = QColor(custom_bg)
            if color.lightness() > 150:
                color = color.darker(230)
            bg = color.name()
            side = color.lighter(112).name()
            card = color.lighter(122).name()
            input_bg = color.darker(118).name()
        border_value = custom_border if (custom_border and QColor(custom_border).isValid()) else None
        border_light = (QColor(border_value).lighter(145).name() if border_value
                        else f"rgba(200,232,255,{light_alpha})")
        border_soft = (border_value if border_value
                       else f"rgba(255,255,255,{soft_alpha})")
        if liquid:
            if not (custom_bg and QColor(custom_bg).isValid()):
                side = ("qlineargradient(x1:0, y1:0, x2:0.6, y2:1, "
                        f"stop:0 rgba(70,96,130,{min(0.95, a + 0.12):.2f}), "
                        f"stop:0.2 rgba(21,31,48,{a:.2f}), "
                        f"stop:1 rgba(12,20,34,{a:.2f}))")
            btn = ("qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #6ab6f7, "
                   "stop:0.45 #3c8bda, stop:1 #2a6dbb)")
            canvas_edge = (f"border:1px solid {border_soft};"
                           f"border-top:1px solid {border_light};")
            side_edge = (f"border-right:1px solid {border_soft};"
                         f"border-top:1px solid {border_light};")
        else:
            canvas_edge = f"border:1px solid {border_soft};"
            side_edge = f"border-right:1px solid {border_soft};"

        canvas = QFrame()
        canvas.setObjectName("pvCanvas")
        canvas.setFixedHeight(208)
        canvas_bg = "transparent"
        canvas.setStyleSheet(f"""
            #pvCanvas {{ background:{canvas_bg}; {canvas_edge} border-radius:{cr}px; }}
            #pvSide {{ background:{side}; {side_edge}
                      border-top-left-radius:{cr - 1 if cr else 0}px;
                      border-bottom-left-radius:{cr - 1 if cr else 0}px; }}
            QLabel {{ background:transparent; color:{c['text']}; }}
            #pvMuted {{ color:{c['muted']}; font-size:8.5pt; }}
            #pvLogo {{ color:{c['accent']}; font-size:10pt; font-weight:700; }}
            #pvNav {{ color:#b9c9dc; font-size:8.5pt; padding:5px 8px; border-radius:7px; }}
            #pvNavSel {{ color:{c['accent_text']}; font-size:8.5pt; font-weight:600;
                        padding:5px 8px; border-radius:7px; background:{c['accent_soft']}; }}
            #pvInput {{ background:{input_bg}; border:1px solid {c['input_line']}; border-radius:{ir}px; }}
            #pvTable {{ background:{table_bg}; border:1px solid {c['card_line']}; border-radius:{max(0, cr - 3)}px; }}
            #pvRow {{ background:transparent; border-bottom:1px solid rgba(255,255,255,0.06); }}
            #pvRowAlt {{ background:{table_alt}; border-bottom:1px solid rgba(255,255,255,0.06); }}
            #pvRowHover {{ background:{row_hover}; border-bottom:1px solid rgba(255,255,255,0.06); }}
            #pvPrimary {{ background:{btn}; border:1px solid rgba(140,200,255,0.45);
                         border-radius:{ir}px; padding:4px 10px; color:#f4faff; font-size:8.5pt; }}
            #pvGhost {{ background:{ghost}; border:1px solid {ghost_line}; border-radius:{ir}px;
                       padding:4px 10px; color:{c['text']}; font-size:8.5pt; }}
            #pvPill {{ background:{card}; border:1px solid {c['card_line']}; border-radius:{dr}px;
                      padding:3px 9px; color:{c['accent_text']}; font-size:8.5pt; }}
            #pvCombo {{ background:{input_bg}; border:1px solid {c['card_line']};
                        border-radius:{dr}px; }}
        """)

        root = QHBoxLayout(canvas)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 迷你侧边栏
        sidebar = QFrame()
        sidebar.setObjectName("pvSide")
        sidebar.setFixedWidth(128)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(12, 12, 12, 12)
        side_layout.setSpacing(3)
        logo = QLabel("⬡  Blender 管家")
        logo.setObjectName("pvLogo")
        side_layout.addWidget(logo)
        side_layout.addSpacing(8)
        for text, selected in (("首页", False), ("Blender 版本", False),
                               ("插件管理", True), ("多版本检测", False), ("设置中心", False)):
            item = QLabel(text)
            item.setObjectName("pvNavSel" if selected else "pvNav")
            side_layout.addWidget(item)
        side_layout.addStretch()
        version = QLabel(f"V{APP_VERSION} · 完全本地运行")
        version.setObjectName("pvMuted")
        side_layout.addWidget(version)
        root.addWidget(sidebar)

        # 迷你内容区
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(14, 12, 14, 12)
        content_layout.setSpacing(8)
        title_row = QHBoxLayout()
        title = QLabel("插件管理")
        title.setStyleSheet(f"font-size:12pt; font-weight:700; color:{c['title']};")
        title_row.addWidget(title)
        title_row.addStretch()
        title_chip = version_chip("4.5", "#2ecc71", radius=chip_r)
        title_chip.setCursor(Qt.ArrowCursor)
        title_row.addWidget(title_chip, 0, Qt.AlignVCenter)
        combo = QFrame()
        combo.setObjectName("pvCombo")
        combo.setFixedHeight(24)
        combo_layout = QHBoxLayout(combo)
        combo_layout.setContentsMargins(9, 0, 7, 0)
        combo_layout.setSpacing(6)
        combo_text = QLabel("Blender 4.5")
        combo_text.setObjectName("pvMuted")
        combo_layout.addWidget(combo_text)
        combo_arrow = QLabel("▾")
        combo_arrow.setObjectName("pvMuted")
        combo_layout.addWidget(combo_arrow)
        title_row.addWidget(combo, 0, Qt.AlignVCenter)
        content_layout.addLayout(title_row)

        search = QFrame()
        search.setObjectName("pvInput")
        search.setFixedHeight(26)
        search_layout = QHBoxLayout(search)
        search_layout.setContentsMargins(9, 0, 9, 0)
        placeholder = QLabel("搜索插件名称 / 模块 / 作者 / 分类")
        placeholder.setObjectName("pvMuted")
        search_layout.addWidget(placeholder)
        search_layout.addStretch()
        content_layout.addWidget(search)

        chips_row = QHBoxLayout()
        chips_row.setSpacing(5)
        for text, color in (("2.93", "#8a97a8"), ("3.6", "#e35d5d"), ("4.2", "#e0b341"),
                            ("4.5", "#2ecc71"), ("5.2", "#2ecc71")):
            chip = version_chip(text, color, radius=chip_r)
            chip.setCursor(Qt.ArrowCursor)
            chips_row.addWidget(chip, 0, Qt.AlignVCenter)
        chips_row.addStretch()
        ghost_button = QLabel("批量禁用")
        ghost_button.setObjectName("pvGhost")
        primary_button = QLabel("批量启用")
        primary_button.setObjectName("pvPrimary")
        chips_row.addWidget(ghost_button)
        chips_row.addWidget(primary_button)
        content_layout.addLayout(chips_row)

        table = QFrame()
        table.setObjectName("pvTable")
        table_layout = QVBoxLayout(table)
        table_layout.setContentsMargins(8, 6, 8, 6)
        table_layout.setSpacing(0)
        rows = (("Craft 材质库", "4.5", "已启用"), ("Auto Mirror", "4.2", "已启用"),
                ("Node Wrangler", "3.6", "已禁用"))
        for index, (name, version_text, state) in enumerate(rows):
            row = QFrame()
            row.setObjectName("pvRowHover" if index == 1 else ("pvRowAlt" if index % 2 else "pvRow"))
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(8, 5, 8, 5)
            name_label = QLabel(name)
            row_layout.addWidget(name_label)
            row_layout.addStretch()
            version_label = QLabel(version_text)
            version_label.setObjectName("pvMuted")
            row_layout.addWidget(version_label)
            row_layout.addSpacing(12)
            state_label = QLabel(state)
            state_label.setObjectName("pvMuted")
            row_layout.addWidget(state_label)
            table_layout.addWidget(row)
        content_layout.addWidget(table, 1)
        root.addWidget(content, 1)
        # 预览画布与内部列表一起按当前卡片圆角裁剪，避免直角色块露出
        enable_rounded_clip(canvas, cr)
        enable_rounded_clip(table, max(0, cr - 3))
        return canvas


class CardPreview(QFrame):
    """设置中心里的固定数据卡片示例。"""

    def __init__(self):
        super().__init__()
        self.setObjectName("cardPreview")
        self.setFixedHeight(208)
        self._background = QPixmap()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)
        header = QHBoxLayout()
        title = QLabel("卡片预览")
        title.setObjectName("cpHead")
        header.addWidget(title)
        header.addStretch()
        layout.addLayout(header)
        self.cards = []
        for name, value, detail in (("版本与环境", "0", "已登记 Blender 版本"),
                                    ("插件状态", "20", "已启用 12 · 未知 8")):
            card = QFrame()
            card.setObjectName("cpCard")
            card.setMinimumHeight(64)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(11, 8, 11, 8)
            card_layout.setSpacing(2)
            for text, object_name in ((name, "cpTitle"), (value, "cpValue"), (detail, "cpDetail")):
                label = QLabel(text)
                label.setObjectName(object_name)
                card_layout.addWidget(label)
            layout.addWidget(card, 1)
            self.cards.append(card)
        layout.addWidget(QLabel("预览与主界面使用同一套数据卡片样式"))
        self.set_theme()

    def set_background(self, pixmap: QPixmap) -> None:
        self._background = pixmap
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        if self._background.isNull():
            painter.fillRect(self.rect(), QColor("#14243a"))
            return
        scaled = self._background.scaled(self.size(), Qt.KeepAspectRatioByExpanding,
                                         Qt.SmoothTransformation)
        painter.drawPixmap((self.width() - scaled.width()) // 2,
                           (self.height() - scaled.height()) // 2, scaled)
        painter.fillRect(self.rect(), QColor(5, 12, 24, 46))

    def set_theme(self, card_radius: int = 12, edge_highlight: int = 60,
                  border_opacity: int = 55, card_opacity: int = 55) -> None:
        c = BASE["glass"]
        radius = max(0, min(24, int(card_radius)))
        edge = max(0.0, min(1.0, int(edge_highlight) / 100.0))
        border = max(0.0, min(1.0, int(border_opacity) / 100.0))
        ca = max(0.08, min(1.0, int(card_opacity) / 100.0))
        line = f"rgba(200,232,255,{0.12 + edge * 0.35:.3f})"
        card_bg = f"rgba(35,52,75,{ca:.3f})"
        card_line = f"rgba(255,255,255,{0.06 + border * 0.28:.3f})"
        self.setStyleSheet(f"""
            QFrame#cardPreview {{ background:rgba(19,34,54,0.92); border:1px solid {line}; border-radius:{radius}px; }}
            QLabel#cpHead {{ color:{c['title']}; font-size:9pt; font-weight:600; background:transparent; }}
            QFrame#cpCard {{ background:{card_bg}; border:1px solid {card_line}; border-top:1px solid {line}; border-radius:{max(0, radius - 2)}px; }}
            QLabel#cpTitle {{ color:{c['muted']}; font-size:8.5pt; background:transparent; }}
            QLabel#cpValue {{ color:{c['accent']}; font-size:15pt; font-weight:700; background:transparent; }}
            QLabel#cpDetail {{ color:{c['muted']}; font-size:8pt; background:transparent; }}
            QLabel {{ color:{c['muted']}; background:transparent; font-size:8pt; }}
        """)
        enable_rounded_clip(self, radius)


# 总览卡片 → 详情分组：每张卡片只显示自己相关的设置分组
SECTION_BOXES = {
    "general": ("scan", "addons", "paths", "versionbar"),
    "test": ("test",),
    "theme": ("theme",),
    "wallpaper": ("wallpaper", "video"),
    "bridge": ("bridge",),
    "prefs": ("prefs",),
    "about": ("about",),
}
SECTION_TITLES = {
    "general": "常规设置",
    "test": "兼容性测试",
    "theme": "主题美化",
    "wallpaper": "壁纸与图标",
    "bridge": "实时桥接",
    "prefs": "自动保存",
    "about": "关于软件",
}
# 首页旧入口传入的分组 key 归并到对应卡片
SECTION_ALIAS = {
    "scan": "general", "addons": "general", "paths": "general",
    "icon": "wallpaper", "personalize": "wallpaper", "autosave": "prefs",
}


class SettingCard(QFrame):
    """设置中心总览里的一张入口卡片：标题、说明和当前状态摘要，整块可点击。"""

    clicked = Signal(str)

    def __init__(self, key: str, title: str, subtitle: str, accent: str):
        super().__init__()
        self.key = key
        self.accent = accent
        self.setObjectName("card")
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(96)
        self.setToolTip(f"进入{title}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)

        line = QFrame()
        line.setFixedHeight(3)
        line.setStyleSheet(
            "background: qlineargradient(x1:0,y1:0,x2:1,y2:0,"
            f" stop:0 rgba(0,0,0,0), stop:0.2 {accent},"
            f" stop:0.8 {accent}, stop:1 rgba(0,0,0,0)); border-radius:1px;")
        layout.addWidget(line)

        head = QHBoxLayout()
        head.setSpacing(8)
        dot = QLabel()
        dot.setFixedSize(10, 10)
        dot.setStyleSheet(
            f"background:{accent}; border-radius:5px;")
        head.addWidget(dot, 0, Qt.AlignTop)
        title_label = QLabel(title)
        title_label.setStyleSheet("font-size:11.5pt; font-weight:650;")
        head.addWidget(title_label, 1)
        head.addWidget(QLabel("›"))
        layout.addLayout(head)

        self.subtitle_label = muted(subtitle)
        self.subtitle_label.setWordWrap(True)
        layout.addWidget(self.subtitle_label)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet(
            f"color:{accent}; font-size:8.5pt; background:transparent;")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        layout.addStretch(1)

    def set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.key)
        super().mouseReleaseEvent(event)


class SettingsPage(BasePage):
    def __init__(self, ctx: AppContext, window):
        super().__init__(ctx, window)
        self._loaded_signature = None
        self._bridge_worker: FunctionWorker | None = None
        # 小尺寸壁纸指示器只在壁纸文件变化时重建，避免每帧缩放
        self._thumb_cache_key: tuple[str, str] = ("", "")
        self._latest_update: dict | None = None
        self._update_workers: list[FunctionWorker] = []
        self._playback_apply_timer = QTimer(self)
        self._playback_apply_timer.setSingleShot(True)
        self._playback_apply_timer.setInterval(10)
        self._playback_apply_timer.timeout.connect(self._apply_playback_controls)
        # 桥接状态要枚举进程，放到切页完成后再在后台刷新，避免点击菜单卡顿
        self._bridge_timer = QTimer(self)
        self._bridge_timer.setSingleShot(True)
        self._bridge_timer.setInterval(150)
        self._bridge_timer.timeout.connect(self._start_bridge_refresh)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 两层结构：0 = 总览卡片（像首页一样的入口），1 = 具体设置详情
        self.view_stack = QStackedWidget()
        outer.addWidget(self.view_stack, 1)
        self.view_stack.addWidget(self._build_landing())

        detail = QWidget()
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        detail_layout.setSpacing(10)
        header = QHBoxLayout()
        self.back_button = QPushButton("‹ 返回设置总览")
        self.back_button.setObjectName("ghost")
        self.back_button.clicked.connect(lambda: self.view_stack.setCurrentIndex(0))
        header.addWidget(self.back_button)
        self.detail_title = SectionTitle("设置中心")
        header.addWidget(self.detail_title)
        header.addStretch()
        self.save_button = QPushButton("保存设置")
        self.save_button.clicked.connect(self.save)
        self.reset_button = QPushButton("恢复默认")
        self.reset_button.setObjectName("ghost")
        self.reset_button.clicked.connect(self.reset)
        header.addWidget(self.reset_button)
        header.addWidget(self.save_button)
        detail_layout.addLayout(header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.scroll = scroll
        content = QWidget()
        scroll.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(6, 10, 6, 14)
        layout.setSpacing(12)
        detail_layout.addWidget(scroll, 1)
        self.view_stack.addWidget(detail)

        # 扫描目录
        scan_box = QGroupBox("Blender 安装扫描目录")
        scan_layout = QVBoxLayout(scan_box)
        scan_layout.addWidget(muted("“自动扫描”会在这些目录中递归查找 blender.exe；可添加 B:\\blender 这类总目录。"))
        row = QHBoxLayout()
        self.scan_list = QListWidget()
        self.scan_list.setMaximumHeight(110)
        row.addWidget(self.scan_list, 1)
        buttons = QVBoxLayout()
        add_scan = QPushButton("添加目录")
        add_scan.clicked.connect(self.add_scan_dir)
        remove_scan = QPushButton("移除选中")
        remove_scan.setObjectName("ghost")
        remove_scan.clicked.connect(lambda: self._remove_item(self.scan_list))
        buttons.addWidget(add_scan)
        buttons.addWidget(remove_scan)
        buttons.addStretch()
        row.addLayout(buttons)
        scan_layout.addLayout(row)
        layout.addWidget(scan_box)

        # 插件目录
        addon_box = QGroupBox("额外插件扫描目录")
        addon_layout = QVBoxLayout(addon_box)
        addon_layout.addWidget(muted("用于 Blender 偏好设置中自定义的 scripts 目录，例如 B:\\blender\\plugin\\addons。"
                                     "添加后会出现在插件管理列表中（只读/启用状态仍以 Blender 偏好为准）。"))
        row2 = QHBoxLayout()
        self.addon_list = QListWidget()
        self.addon_list.setMaximumHeight(110)
        row2.addWidget(self.addon_list, 1)
        buttons2 = QVBoxLayout()
        add_addon = QPushButton("添加目录")
        add_addon.clicked.connect(self.add_addon_dir)
        remove_addon = QPushButton("移除选中")
        remove_addon.setObjectName("ghost")
        remove_addon.clicked.connect(lambda: self._remove_item(self.addon_list))
        buttons2.addWidget(add_addon)
        buttons2.addWidget(remove_addon)
        buttons2.addStretch()
        row2.addLayout(buttons2)
        addon_layout.addLayout(row2)
        layout.addWidget(addon_box)

        # 路径
        path_box = QGroupBox("目录")
        form = QFormLayout(path_box)
        self.backup_edit = QLineEdit()
        self.backup_edit.setReadOnly(True)
        backup_row = QHBoxLayout()
        backup_row.addWidget(self.backup_edit, 1)
        choose_backup = QPushButton("浏览")
        choose_backup.setObjectName("ghost")
        choose_backup.clicked.connect(self.choose_backup_dir)
        backup_row.addWidget(choose_backup)
        backup_widget = QWidget()
        backup_widget.setLayout(backup_row)
        form.addRow("插件备份目录", backup_widget)
        self.log_edit = QLineEdit()
        self.log_edit.setReadOnly(True)
        log_row = QHBoxLayout()
        log_row.addWidget(self.log_edit, 1)
        choose_log = QPushButton("浏览")
        choose_log.setObjectName("ghost")
        choose_log.clicked.connect(self.choose_log_dir)
        log_row.addWidget(choose_log)
        log_widget = QWidget()
        log_widget.setLayout(log_row)
        form.addRow("测试日志目录", log_widget)
        data_row = QHBoxLayout()
        self.data_edit = QLineEdit()
        self.data_edit.setReadOnly(True)
        change_data = QPushButton("更改数据库位置")
        change_data.setObjectName("ghost")
        change_data.clicked.connect(self.change_data_dir)
        open_data = QPushButton("打开目录")
        open_data.setObjectName("ghost")
        open_data.clicked.connect(lambda: open_path(str(self.ctx.store.path.parent)))
        data_row.addWidget(self.data_edit, 1)
        data_row.addWidget(change_data)
        data_row.addWidget(open_data)
        data_widget = QWidget()
        data_widget.setLayout(data_row)
        form.addRow("本地数据库", data_widget)
        layout.addWidget(path_box)

        # 测试
        test_box = QGroupBox("兼容性测试")
        form2 = QFormLayout(test_box)
        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(20, 1800)
        self.timeout_spin.setSuffix(" 秒")
        form2.addRow("单个插件测试超时", self.timeout_spin)
        self.concurrency_spin = QSpinBox()
        self.concurrency_spin.setRange(1, 8)
        self.concurrency_spin.setSuffix(" 个并行")
        form2.addRow("测试并发数量", self.concurrency_spin)
        self.notify_check = QCheckBox("测试完成后发送桌面通知")
        form2.addRow("", self.notify_check)
        self.confirm_check = QCheckBox("批量测试前显示安全提示")
        form2.addRow("", self.confirm_check)
        layout.addWidget(test_box)

        # 实时状态桥接
        bridge_box = QGroupBox("实时状态桥接（运行中的 Blender）")
        bridge_layout = QVBoxLayout(bridge_box)
        bridge_layout.addWidget(muted(
            "Blender 运行时，管理器通过安装在各版本 <scripts>/startup 目录里的 bm_bridge.py 读取"
            "“当前实际启用”的插件（即使在 Blender 里改了没保存也能同步），并且可以在你正在运行的"
            " Blender 内部直接启用/禁用插件（不重启 Blender、不另起进程）。只监听 127.0.0.1，"
            "不修改任何插件文件；Blender 关闭后自动回退到 userpref.blend 的已保存状态。"
            "桥接 v1.1 起支持在运行实例内切换，更新后需要重启 Blender 才生效。"))
        self.bridge_list = QListWidget()
        self.bridge_list.setMaximumHeight(150)
        bridge_layout.addWidget(self.bridge_list)
        bridge_row = QHBoxLayout()
        install_bridge = QPushButton("安装 / 更新桥接")
        install_bridge.clicked.connect(self.install_bridge_selected)
        remove_bridge = QPushButton("移除桥接")
        remove_bridge.setObjectName("ghost")
        remove_bridge.clicked.connect(self.remove_bridge_selected)
        open_bridge = QPushButton("打开桥接目录")
        open_bridge.setObjectName("ghost")
        open_bridge.clicked.connect(self.open_bridge_dir)
        bridge_row.addWidget(install_bridge)
        bridge_row.addWidget(remove_bridge)
        bridge_row.addWidget(open_bridge)
        bridge_row.addStretch()
        bridge_layout.addLayout(bridge_row)
        self.bridge_auto = QCheckBox("切到某个版本时自动安装 / 更新该版本的桥接")
        bridge_layout.addWidget(self.bridge_auto)
        layout.addWidget(bridge_box)

        # 偏好设置自动保存
        save_box = QGroupBox("偏好设置与插件状态自动保存")
        save_layout = QVBoxLayout(save_box)
        save_layout.addWidget(muted(
            "只在 Blender 由本软件启动时生效：Blender 退出后检查偏好设置是否发生变化，"
            "有变化才创建设置快照；从桌面直接打开 Blender 不会触发。"
            "自动保存只读取 userpref.blend 和插件目录，不会再次启动 Blender，通常几秒内完成。"
            "每份设置快照包含完整的 userpref.blend 与插件安装 / 启用清单。"
            "「与出厂默认不同」的修改项清单在“Blender 版本 → 偏好设置 → 修改项”里手动读取，"
            "支持逐项编辑并一键写回；自动保存本身不做差异分析，保持快速。"))
        self.prefs_autosave = QCheckBox("启用自动保存（管家启动 Blender，退出后检查）")
        save_layout.addWidget(self.prefs_autosave)
        keep_row = QHBoxLayout()
        keep_row.addWidget(QLabel("每个版本最多保留"))
        self.prefs_keep = QSpinBox()
        self.prefs_keep.setRange(1, 100)
        self.prefs_keep.setSuffix(" 份")
        keep_row.addWidget(self.prefs_keep)
        open_snapshots = QPushButton("打开保存目录")
        open_snapshots.setObjectName("ghost")
        open_snapshots.clicked.connect(self.open_snapshot_dir)
        keep_row.addWidget(open_snapshots)
        keep_row.addStretch()
        save_layout.addLayout(keep_row)
        save_layout.addWidget(muted(
            "超过保留数量或保存超过 30 天的设置快照会被自动删除；"
            "若某个版本连续 30 天没有新的设置变化，最新一份设置快照会自动转为永久保存，"
            "不再被数量或时间规则清理。也可以在“Blender 版本 → 偏好设置”里手动保存或固定。"))
        layout.addWidget(save_box)

        # 外观：软件只保留深空玻璃，不再提供主题切换，只调节同一主题的设计令牌
        theme_box = QGroupBox("深空玻璃主题")
        theme_layout = QFormLayout(theme_box)
        theme_layout.setVerticalSpacing(14)

        def slider_row(slider: QSlider, value_label: QLabel) -> QWidget:
            row = QWidget()
            row.setMinimumHeight(30)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 2, 0, 2)
            row_layout.addWidget(slider, 1)
            row_layout.addWidget(value_label)
            return row

        def radius_slider(maximum: int, value: int, tip: str):
            slider = QSlider(Qt.Horizontal)
            slider.setRange(0, maximum)
            slider.setSingleStep(1)
            slider.setPageStep(4)
            slider.setValue(value)
            slider.setToolTip(tip)
            label = muted(f"{value} px")
            label.setMinimumWidth(48)
            slider.valueChanged.connect(self._update_theme_preview)
            return slider, label

        self.liquid_check = QCheckBox("玻璃效果（边缘高光 / 渐变 / 反射），关闭后仍保持深蓝配色")
        self.liquid_check.setChecked(True)
        self.liquid_check.setToolTip("只控制玻璃特效，不会切换到其他主题")
        self.liquid_check.toggled.connect(self._update_theme_preview)
        theme_layout.addRow("", self.liquid_check)

        self.edge_highlight = QSlider(Qt.Horizontal)
        self.edge_highlight.setRange(0, 100)
        self.edge_highlight.setSingleStep(1)
        self.edge_highlight.setPageStep(5)
        self.edge_highlight.setValue(60)
        self.edge_highlight.setToolTip("调节卡片、输入框与弹出层边缘高光的亮度")
        self.edge_highlight_value = muted("60%")
        self.edge_highlight_value.setMinimumWidth(48)
        self.edge_highlight.valueChanged.connect(self._update_theme_preview)
        theme_layout.addRow("边缘高光强度",
                           slider_row(self.edge_highlight, self.edge_highlight_value))

        self.card_radius, self.card_radius_value = radius_slider(
            24, 12, "卡片、分组面板与表格的圆角")
        theme_layout.addRow("卡片圆角", slider_row(self.card_radius, self.card_radius_value))

        self.input_radius, self.input_radius_value = radius_slider(
            20, 8, "输入框、下拉框与文本框的圆角")
        theme_layout.addRow("输入框圆角", slider_row(self.input_radius, self.input_radius_value))
        # 下拉列表圆角固定使用默认值 10，不再提供滑块
        self._dropdown_radius_fixed = 10

        self.chip_radius = QSlider(Qt.Horizontal)
        self.chip_radius.setRange(0, 24)
        self.chip_radius.setSingleStep(1)
        self.chip_radius.setPageStep(4)
        self.chip_radius.setValue(8)
        self.chip_radius.setToolTip("无级调节：0 为直角，数值越大越圆，24 接近胶囊/圆形")
        self.chip_radius_value = muted("8 px")
        self.chip_radius_value.setMinimumWidth(48)
        self.chip_radius.valueChanged.connect(self._update_theme_preview)
        theme_layout.addRow("版本标识圆角",
                           slider_row(self.chip_radius, self.chip_radius_value))

        self.border_opacity = QSlider(Qt.Horizontal)
        self.border_opacity.setRange(0, 100)
        self.border_opacity.setSingleStep(1)
        self.border_opacity.setPageStep(5)
        self.border_opacity.setValue(55)
        self.border_opacity.setToolTip("调节面板、卡片与输入框边框的透明度")
        self.border_opacity_value = muted("55%")
        self.border_opacity_value.setMinimumWidth(48)
        self.border_opacity.valueChanged.connect(self._update_theme_preview)
        theme_layout.addRow("边框透明度",
                           slider_row(self.border_opacity, self.border_opacity_value))

        self.card_opacity = QSlider(Qt.Horizontal)
        self.card_opacity.setRange(8, 100)
        self.card_opacity.setSingleStep(1)
        self.card_opacity.setPageStep(5)
        self.card_opacity.setValue(55)
        self.card_opacity.setToolTip("统一调节全软件卡片、分组面板与列表的透明度")
        self.card_opacity_value = muted("55%")
        self.card_opacity_value.setMinimumWidth(48)
        self.card_opacity.valueChanged.connect(self._update_theme_preview)
        theme_layout.addRow("卡片列表透明度",
                           slider_row(self.card_opacity, self.card_opacity_value))

        self.custom_bg_color = ""
        self.custom_border_color = ""
        self.bg_swatch = QPushButton("默认")
        self.bg_swatch.setObjectName("colorSwatch")
        self.bg_swatch.setToolTip("选择界面底色（会自动压暗，保证文字清晰）")
        self.bg_swatch.clicked.connect(self.pick_bg_color)
        self.border_swatch = QPushButton("默认")
        self.border_swatch.setObjectName("colorSwatch")
        self.border_swatch.setToolTip("选择玻璃面板、卡片与输入框的边框色")
        self.border_swatch.clicked.connect(self.pick_border_color)
        reset_colors = QPushButton("恢复默认色")
        reset_colors.setObjectName("ghost")
        reset_colors.clicked.connect(self.reset_colors)
        color_row = QHBoxLayout()
        color_row.addWidget(self.bg_swatch)
        color_row.addWidget(self.border_swatch)
        color_row.addWidget(reset_colors)
        color_row.addStretch()
        color_widget = QWidget()
        color_widget.setLayout(color_row)
        theme_layout.addRow("自定义配色", color_widget)
        self._sync_color_swatches()

        self.theme_preview = ThemePreview()
        self.card_preview = CardPreview()
        preview_row = QWidget()
        preview_layout = QHBoxLayout(preview_row)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(10)
        preview_layout.addWidget(self.theme_preview, 1)
        preview_layout.addWidget(self.card_preview, 1)
        theme_layout.addRow(preview_row)
        theme_layout.addRow("", muted(
            "左侧为整体界面，右侧为固定数据卡片示例；两者都使用当前壁纸和深空玻璃主题，"
            "拖动上方滑块即可实时预览。"))

        layout.addWidget(theme_box)

        # 版本卡片栏：常驻显示位置与显示规则
        versionbar_box = QGroupBox("版本选择栏")
        versionbar_layout = QFormLayout(versionbar_box)
        self.version_bar_position = QComboBox()
        for key, label in (("top", "上方"), ("right", "右侧"), ("bottom", "底部")):
            self.version_bar_position.addItem(label, key)
        self.version_bar_position.setToolTip(
            "决定版本卡片栏出现在页面区域的上方、右侧还是底部")
        versionbar_layout.addRow("显示位置", self.version_bar_position)
        versionbar_layout.addRow("", muted(
            "版本卡片栏会常驻在首页、插件管理、插件安装、多版本检测、备份与迁移等页面，"
            "“Blender 版本”和“设置中心”不显示。卡片按启动次数与最近使用时间排序，"
            "选中卡片高亮；数量随窗口大小自适应，启动按钮固定在卡片组末端。"))

        layout.addWidget(versionbar_box)

        # 壁纸与图标：把设置中心的主题板块里最常用的两项单独拎出来，先预览再保存
        personalize_box = QGroupBox("壁纸与图标")
        p_layout = QFormLayout(personalize_box)
        wp_row = QHBoxLayout()
        self.wallpaper_thumb = QLabel()
        self.wallpaper_thumb.setFixedSize(110, 62)
        self.wallpaper_thumb.setAlignment(Qt.AlignCenter)
        self.wallpaper_thumb.setStyleSheet(
            "background:rgba(255,255,255,0.04); border:1px solid rgba(255,255,255,0.12);"
            "border-radius:6px;")
        wp_row.addWidget(self.wallpaper_thumb)
        wp_info = QVBoxLayout()
        self.wallpaper_name = muted("未设置壁纸")
        wp_info.addWidget(self.wallpaper_name)
        self.wallpaper_open = QPushButton("打开壁纸设置…")
        self.wallpaper_open.clicked.connect(self.open_wallpaper_dialog)
        wp_info.addWidget(self.wallpaper_open)
        wp_info.addStretch(1)
        wp_row.addLayout(wp_info, 1)
        wp_widget = QWidget()
        wp_widget.setLayout(wp_row)
        p_layout.addRow("动态壁纸 / 背景", wp_widget)

        icon_row = QHBoxLayout()
        self.icon_preview = QLabel()
        self.icon_preview.setFixedSize(48, 48)
        self.icon_preview.setAlignment(Qt.AlignCenter)
        self.icon_preview.setStyleSheet(
            "background:rgba(255,255,255,0.04); border:1px solid rgba(255,255,255,0.12);"
            "border-radius:6px;")
        icon_row.addWidget(self.icon_preview)
        icon_info = QVBoxLayout()
        self.icon_name = muted("默认图标")
        icon_info.addWidget(self.icon_name)
        self.icon_open = QPushButton("更换图标…")
        self.icon_open.clicked.connect(self.open_icon_dialog)
        icon_info.addWidget(self.icon_open)
        icon_info.addStretch(1)
        icon_row.addLayout(icon_info, 1)
        icon_widget = QWidget()
        icon_widget.setLayout(icon_row)
        p_layout.addRow("软件图标", icon_widget)
        p_layout.addRow("", muted(
            "壁纸支持本地视频 / 动图 / 图片，铺满主窗口背景；图标可自定义，"
            "应用后标题栏、任务栏与托盘同步更换。均先预览，确认后再保存。"))
        layout.addWidget(personalize_box)

        # 壁纸新帧到达：实时刷新主题预览卡片（可见时）；小指示器仅在文件变化时重建
        wallpaper = getattr(self.window, "wallpaper", None)
        if wallpaper is not None:
            wallpaper.frameChanged.connect(self._on_wallpaper_frame)

        video_box = QGroupBox("视频播放参数")
        video_layout = QFormLayout(video_box)
        self.wallpaper_pause_blender = QCheckBox("Blender 运行时暂停壁纸")
        self.wallpaper_pause_blender.setToolTip("检测到 Blender 进程时暂停视频或动图，减少资源占用")
        video_layout.addRow("资源节省", self.wallpaper_pause_blender)
        self.wallpaper_refresh = QComboBox()
        for rate in (5, 10, 15, 20, 30, 60):
            self.wallpaper_refresh.addItem(f"{rate} FPS", rate)
        self.wallpaper_refresh.setToolTip("限制画面更新频率，不改变视频解码帧率")
        video_layout.addRow("画面更新上限", self.wallpaper_refresh)
        self.wallpaper_muted = QCheckBox("静音")
        video_layout.addRow("音频", self.wallpaper_muted)
        self.wallpaper_volume = QSlider(Qt.Horizontal)
        self.wallpaper_volume.setRange(0, 100)
        self.wallpaper_volume_value = muted("30%")
        self.wallpaper_volume_reset = QPushButton("恢复默认")
        self.wallpaper_volume_reset.setObjectName("ghost")
        self.wallpaper_volume_reset.setToolTip("恢复音量默认值：30%")
        volume_row = QHBoxLayout()
        volume_row.addWidget(self.wallpaper_volume, 1)
        volume_row.addWidget(self.wallpaper_volume_reset)
        volume_row.addWidget(self.wallpaper_volume_value)
        volume_widget = QWidget()
        volume_widget.setLayout(volume_row)
        video_layout.addRow("音量", volume_widget)
        self.wallpaper_volume.valueChanged.connect(self._on_wallpaper_volume_changed)
        self.wallpaper_volume_reset.clicked.connect(lambda: self.wallpaper_volume.setValue(30))
        self.wallpaper_volume.setEnabled(True)
        self.wallpaper_speed = QSlider(Qt.Horizontal)
        self.wallpaper_speed.setRange(25, 200)
        self.wallpaper_speed.setValue(100)
        self.wallpaper_speed_value = muted("1.00×")
        self.wallpaper_speed_reset = QPushButton("恢复默认")
        self.wallpaper_speed_reset.setObjectName("ghost")
        self.wallpaper_speed_reset.setToolTip("恢复播放速度默认值：1.00×")
        speed_row = QHBoxLayout()
        speed_row.addWidget(self.wallpaper_speed, 1)
        speed_row.addWidget(self.wallpaper_speed_reset)
        speed_row.addWidget(self.wallpaper_speed_value)
        speed_widget = QWidget()
        speed_widget.setLayout(speed_row)
        video_layout.addRow("播放速度", speed_widget)
        self.wallpaper_speed.valueChanged.connect(self._on_wallpaper_speed_changed)
        self.wallpaper_speed_reset.clicked.connect(lambda: self.wallpaper_speed.setValue(100))
        video_layout.addRow("", muted("调节播放速度会自动静音，避免音频失真。"))
        self.wallpaper_pause_away = QCheckBox("切换到其他应用或最小化时暂停")
        self._loading_playback_settings = False
        self.wallpaper_pause_blender.toggled.connect(self._apply_playback_controls)
        self.wallpaper_refresh.currentIndexChanged.connect(self._apply_playback_controls)
        self.wallpaper_muted.toggled.connect(self._apply_playback_controls)
        self.wallpaper_pause_away.toggled.connect(self._apply_playback_controls)
        video_layout.addRow("离开管家", self.wallpaper_pause_away)
        video_layout.addRow("", muted("播放参数更改后立即生效并保存。速度适用于视频与动图；静态图片不受影响。刷新率只限制画面更新，不改变视频解码帧率。"))
        layout.addWidget(video_box)

        # 关于软件：上方软件名，下方 GitHub 地址，手动检查更新与开源非商业声明
        about_box = QGroupBox("关于软件")
        about_layout = QVBoxLayout(about_box)
        about_layout.setSpacing(10)
        colors = BASE["glass"]
        app_label = QLabel(APP_NAME)
        app_label.setStyleSheet(
            f"font-size:20pt; font-weight:800; color:{colors['text']}; background:transparent;")
        about_layout.addWidget(app_label)
        github_link = QLabel(
            f'<a href="{GITHUB_URL}" style="color:{colors["accent_text"]};'
            f' text-decoration:none;">{GITHUB_URL}</a>')
        github_link.setTextFormat(Qt.RichText)
        github_link.setOpenExternalLinks(True)
        github_link.setToolTip("在浏览器中打开 GitHub 项目主页")
        about_layout.addWidget(github_link)
        about_layout.addWidget(muted(
            f"当前版本 V{APP_VERSION} · Windows 便携版 · 源码与更新发布在 GitHub"))
        update_row = QHBoxLayout()
        self.update_button = QPushButton("检查更新")
        self.update_button.setToolTip("从 GitHub 查询最新发布版本（仅手动触发）")
        self.update_button.clicked.connect(self._check_update)
        update_row.addWidget(self.update_button)
        self.update_status = QLabel("点击“检查更新”查询 GitHub 上的最新版本")
        self.update_status.setWordWrap(True)
        self.update_status.setStyleSheet(
            f"color:{colors['muted']}; background:transparent;")
        update_row.addWidget(self.update_status, 1)
        about_layout.addLayout(update_row)
        about_layout.addWidget(muted(
            "本软件由 AI 编程完成，开源分享仅供学习交流，禁止任何形式的商业行为。"
            "使用本软件即表示同意 PolyForm Noncommercial 1.0.0 许可证。"))
        layout.addWidget(about_box)

        self._groups = {
            "scan": scan_box,
            "addons": addon_box,
            "paths": path_box,
            "test": test_box,
            "bridge": bridge_box,
            "prefs": save_box,
            "theme": theme_box,
            "versionbar": versionbar_box,
            "wallpaper": personalize_box,
            "video": video_box,
            "icon": personalize_box,
            "about": about_box,
        }

        note = muted("启用状态优先读运行中的 Blender（实时），Blender 未运行时读取该版本自己的"
                     " userpref.blend；文件被压缩、缺失或无法解析时显示“状态未知”，不会猜。"
                     "所有数据都保存在本地，不上传网络。")
        self.note_label = note
        layout.addWidget(note)
        layout.addStretch()

        self.ctx.settingsChanged.connect(self.load)

    # ---------- 总览卡片 ----------
    def _build_landing(self) -> QWidget:
        """设置中心总览：把常规设置、主题美化等拆成卡片，点击进入详情。"""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.addWidget(SectionTitle("设置中心"))
        header.addStretch()
        layout.addLayout(header)
        tip = muted("像首页一样按卡片分类：点击任意卡片进入对应设置；右上角可保存或恢复默认。")
        tip.setWordWrap(True)
        layout.addWidget(tip)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        scroll.setWidget(body)
        grid = QGridLayout(body)
        grid.setContentsMargins(6, 6, 6, 10)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)

        self._cards: dict[str, SettingCard] = {}
        cards = [
            ("general", "常规设置", "扫描目录、额外插件目录与数据位置", "#5ec8f2"),
            ("test", "兼容性测试", "单个超时、并发数量与完成通知", "#a78bfa"),
            ("theme", "主题美化", "深空玻璃外观与自定义配色", "#4ade80"),
            ("wallpaper", "壁纸与图标", "动态壁纸、暗化虚化与软件图标", "#fb923c"),
            ("bridge", "实时桥接", "运行中的 Blender 状态同步", "#22d3ee"),
            ("prefs", "自动保存", "偏好设置快照、保留份数与自动清理", "#f472b6"),
            ("about", "关于软件", "版本信息、GitHub 地址与更新检查", "#c084fc"),
        ]
        for index, (key, title, subtitle, accent) in enumerate(cards):
            card = SettingCard(key, title, subtitle, accent)
            card.clicked.connect(self.show_detail)
            self._cards[key] = card
            grid.addWidget(card, index // 2, index % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addWidget(scroll, 1)
        return page

    def _refresh_cards(self) -> None:
        """根据当前设置刷新每张卡片的状态摘要。"""
        if not getattr(self, "_cards", None):
            return
        settings = self.ctx.store.settings

        def text(key: str) -> str:
            if key == "general":
                return (f"{len(settings.get('scan_dirs', []) or [])} 个扫描目录 · "
                        f"{len(settings.get('extra_addon_dirs', []) or [])} 个插件目录")
            if key == "test":
                return (f"超时 {int(settings.get('test_timeout', 120) or 120)} 秒 · "
                        f"并发 {int(settings.get('test_concurrency', 2) or 2)}")
            if key == "theme":
                effect = "玻璃效果开" if settings.get("liquid_glass", True) else "玻璃效果关"
                return (f"深空玻璃 · {effect} · "
                        f"卡片圆角 {int(settings.get('card_radius', 12) or 0)} px")
            if key == "wallpaper":
                engine = getattr(self.window, "wallpaper", None)
                if engine is not None and engine.is_active():
                    kind = {"video": "视频", "gif": "动图", "image": "图片"}.get(
                        engine.kind(), engine.kind())
                    return f"{kind} · {Path(engine.path()).name}"
                return "未设置壁纸" if not self.ctx.store.settings.get("wallpaper_path") \
                    else "壁纸未加载"
            if key == "bridge":
                return ("切换版本时自动安装：开" if settings.get("auto_install_bridge", True)
                        else "切换版本时自动安装：关")
            if key == "prefs":
                return (f"自动保存 {'开' if settings.get('prefs_autosave', True) else '关'} · "
                        f"保留 {int(settings.get('prefs_keep_count', 10) or 10)} 份")
            if key == "about":
                latest = getattr(self, "_latest_update", None)
                if latest and latest.get("newer"):
                    return f"发现新版本 {latest.get('tag')} · 点此查看"
                return f"V{APP_VERSION} · 开源非商业 · 手动检查更新"
            return ""

        for key, card in self._cards.items():
            card.set_status(text(key))

    # ---------- 关于软件 / 更新检查 ----------
    def _check_update(self) -> None:
        self.update_button.setEnabled(False)
        self._set_update_status("正在检查 GitHub 更新…")
        worker = FunctionWorker(check_latest_version)
        worker.done.connect(self._update_checked)
        worker.failed.connect(self._update_check_failed)
        worker.finished.connect(lambda w=worker: self._forget_update_worker(w))
        self._update_workers.append(worker)
        worker.start()

    def _forget_update_worker(self, worker: FunctionWorker) -> None:
        try:
            self._update_workers.remove(worker)
        except ValueError:
            pass

    def _set_update_status(self, text: str = "", url: str = "") -> None:
        colors = BASE["glass"]
        if url:
            self.update_status.setText(
                f'<a href="{url}" style="color:{colors["accent_text"]};'
                f' text-decoration:none;">{text}</a>')
            self.update_status.setTextFormat(Qt.RichText)
            self.update_status.setOpenExternalLinks(True)
            self.update_status.setCursor(Qt.PointingHandCursor)
        else:
            self.update_status.setText(text)
            self.update_status.setTextFormat(Qt.PlainText)
            self.update_status.setOpenExternalLinks(False)
            self.update_status.setCursor(Qt.ArrowCursor)
        self.update_status.setStyleSheet(
            f"color:{colors['muted']}; background:transparent;")

    def _update_checked(self, result: dict) -> None:
        self.update_button.setEnabled(True)
        result = result or {}
        if not result.get("ok"):
            message = str(result.get("message") or "检查更新失败")
            self._set_update_status(message)
            self.ctx.statusMessage.emit("检查更新失败：" + message)
            return
        tag = str(result.get("tag") or "")
        if not tag:
            self._set_update_status("GitHub 上暂无发布版本，当前已是最新开发版")
            return
        if result.get("newer"):
            self._latest_update = result
            self._set_update_status(
                f"发现新版本 {tag}，点击前往 GitHub 下载",
                str(result.get("url") or GITHUB_URL))
            self.ctx.statusMessage.emit(f"发现新版本 {tag}，可前往 GitHub 更新")
            self._refresh_cards()
        else:
            self._latest_update = None
            self._set_update_status(f"已是最新版本（{tag}）")
            self._refresh_cards()

    def _update_check_failed(self, message: str, _trace: str = "") -> None:
        self.update_button.setEnabled(True)
        self._set_update_status("检查更新失败：" + message)
        self.ctx.statusMessage.emit("检查更新失败：" + message)

    def show_detail(self, key: str) -> None:
        """从总览卡片进入二级设置页：只显示该卡片对应的分组。"""
        section = SECTION_ALIAS.get(key, key)
        groups = getattr(self, "_groups", {})
        allowed_keys = SECTION_BOXES.get(section, ())
        allowed = {groups[k] for k in allowed_keys if k in groups}
        for box in set(groups.values()):
            box.setVisible(box in allowed)
        # 底部说明只属于插件启用状态，仅常规设置里显示
        self.note_label.setVisible(section == "general")
        title = SECTION_TITLES.get(section)
        self.detail_title.setText(f"设置中心 · {title}" if title else "设置中心")
        self.view_stack.setCurrentIndex(1)
        if section == "theme":
            self._refresh_wallpaper_previews()
        first = next((groups[k] for k in allowed_keys if k in groups), None)
        if first is not None:
            self.scroll.ensureWidgetVisible(first, 0, 16)
            self.ctx.statusMessage.emit(f"已打开设置分组：{first.title()}")

    def focus_group(self, key: str) -> None:
        """从首页快捷按钮跳转过来时，直接打开详情并定位到对应设置分组。"""
        self.show_detail(key)

    def on_show(self) -> None:
        # 从侧边栏进入时先展示总览；若随后由首页快捷入口调用 focus_group，会再进入详情
        self.view_stack.setCurrentIndex(0)
        # 设置项与版本数量没变化时跳过整页回填，切页更跟手
        if self._load_signature() != self._loaded_signature:
            self.load()
        self._refresh_cards()
        self._bridge_timer.start(150)

    def _load_signature(self) -> tuple:
        settings = self.ctx.store.settings
        return (
            tuple(str(x) for x in settings.get("scan_dirs", [])),
            tuple(str(x) for x in settings.get("extra_addon_dirs", [])),
            settings.get("backup_dir", ""),
            settings.get("log_dir", ""),
            settings.get("test_timeout"),
            settings.get("test_concurrency"),
            settings.get("notify_on_test_finish"),
            settings.get("confirm_before_test"),
            settings.get("theme"),
            settings.get("liquid_glass"),
            settings.get("edge_highlight"),
            settings.get("card_opacity"),
            settings.get("version_popup_opacity"),
            settings.get("card_radius"),
            settings.get("input_radius"),
            settings.get("border_opacity"),
            settings.get("custom_bg"),
            settings.get("custom_border"),
            settings.get("wallpaper_pause_blender"),
            settings.get("wallpaper_refresh_rate"),
            settings.get("wallpaper_muted"),
            settings.get("wallpaper_volume"),
            settings.get("wallpaper_speed"),
            settings.get("wallpaper_pause_when_away"),
            settings.get("version_chip_radius"),
            settings.get("version_bar_position"),
            settings.get("auto_install_bridge"),
            settings.get("prefs_autosave"),
            settings.get("prefs_keep_count"),
            str(self.ctx.store.path),
            tuple(version.exe.lower() for version in self.ctx.versions()),
        )

    def _start_bridge_refresh(self) -> None:
        versions = list(self.ctx.versions())
        if not versions:
            return
        if self._bridge_worker and self._bridge_worker.isRunning():
            return
        self._bridge_worker = FunctionWorker(self._bridge_lines_job, versions)
        self._bridge_worker.done.connect(self._bridge_lines_done)
        self._bridge_worker.start()

    @staticmethod
    def _bridge_lines_job(versions: list) -> list[str]:
        lines = []
        for version in versions:
            installed = live_bridge.installed(version)
            running = live_bridge.is_running(version)
            instances = len(live_bridge.alive_instances(version)) if running else 0
            state = "已安装" if installed else "未安装"
            if running:
                state += f" · Blender 运行中（已连接 {instances} 个实例）" if instances else " · Blender 运行中（未连上）"
            lines.append(f"Blender {version.version} · 桥接{state} · {version.exe}")
        return lines

    def _bridge_lines_done(self, lines: list) -> None:
        lines = [str(x) for x in (lines or [])]
        if len(lines) != self.bridge_list.count():
            self.bridge_list.clear()
            self.bridge_list.addItems(lines)
            return
        for index, text in enumerate(lines):
            item = self.bridge_list.item(index)
            if item is not None and item.text() != text:
                item.setText(text)

    def wait_background(self, timeout_ms: int = 3000) -> bool:
        worker = self._bridge_worker
        if worker and worker.isRunning():
            return worker.wait(timeout_ms)
        return True

    def load(self) -> None:
        settings = self.ctx.store.settings
        self._loading_playback_settings = True
        self.scan_list.clear()
        self.scan_list.addItems([str(x) for x in settings.get("scan_dirs", []) if x])
        self.addon_list.clear()
        self.addon_list.addItems([str(x) for x in settings.get("extra_addon_dirs", []) if x])
        self.backup_edit.setText(settings.get("backup_dir", ""))
        self.log_edit.setText(settings.get("log_dir", ""))
        self.timeout_spin.setValue(int(settings.get("test_timeout", 120) or 120))
        self.concurrency_spin.setValue(int(settings.get("test_concurrency", 2) or 2))
        self.notify_check.setChecked(bool(settings.get("notify_on_test_finish", True)))
        self.confirm_check.setChecked(bool(settings.get("confirm_before_test", True)))
        def set_slider(slider: QSlider, key: str, default: int, low: int, high: int) -> None:
            try:
                value = int(settings.get(key, default) or default)
            except (TypeError, ValueError):
                value = default
            slider.blockSignals(True)
            slider.setValue(max(low, min(high, value)))
            slider.blockSignals(False)

        set_slider(self.edge_highlight, "edge_highlight", 60, 0, 100)
        set_slider(self.card_opacity, "card_opacity", 55, 8, 100)
        set_slider(self.card_radius, "card_radius", 12, 0, 24)
        set_slider(self.input_radius, "input_radius", 8, 0, 20)
        set_slider(self.border_opacity, "border_opacity", 55, 0, 100)
        set_slider(self.chip_radius, "version_chip_radius", 8, 0, 24)
        self.liquid_check.blockSignals(True)
        self.liquid_check.setChecked(bool(settings.get("liquid_glass", True)))
        self.liquid_check.blockSignals(False)
        self.custom_bg_color = str(settings.get("custom_bg") or "")
        self.custom_border_color = str(settings.get("custom_border") or "")
        self._sync_color_swatches()
        self._update_theme_preview()
        position = str(settings.get("version_bar_position", "top") or "top")
        position_index = self.version_bar_position.findData(position)
        self.version_bar_position.setCurrentIndex(position_index if position_index >= 0 else 0)
        self.bridge_auto.setChecked(bool(settings.get("auto_install_bridge", True)))
        self.prefs_autosave.setChecked(bool(settings.get("prefs_autosave", True)))
        try:
            keep = int(settings.get("prefs_keep_count", prefs_backup.DEFAULT_KEEP) or 0)
        except (TypeError, ValueError):
            keep = prefs_backup.DEFAULT_KEEP
        self.prefs_keep.setValue(max(1, min(100, keep)))
        self.fill_bridge_list()
        self.data_edit.setText(str(self.ctx.store.path))
        self.data_edit.setCursorPosition(0)
        self.data_edit.setToolTip(str(self.ctx.store.path))
        playback_controls = (self.wallpaper_pause_blender, self.wallpaper_refresh,
                             self.wallpaper_muted, self.wallpaper_volume,
                             self.wallpaper_speed, self.wallpaper_pause_away)
        blockers = [QSignalBlocker(control) for control in playback_controls]
        self.wallpaper_pause_blender.setChecked(bool(settings.get("wallpaper_pause_blender", True)))
        refresh_rate = int(settings.get("wallpaper_refresh_rate", 20) or 20)
        self.wallpaper_refresh.setCurrentIndex(max(0, self.wallpaper_refresh.findData(refresh_rate)))
        self.wallpaper_muted.setChecked(bool(settings.get("wallpaper_muted", True)))
        self.wallpaper_volume.setValue(max(0, min(100, int(settings.get("wallpaper_volume", 30) or 0))))
        self.wallpaper_speed.setValue(max(25, min(200, round(float(settings.get("wallpaper_speed", 1.0)) * 100))))
        self.wallpaper_pause_away.setChecked(bool(settings.get("wallpaper_pause_when_away", False)))
        del blockers
        self.wallpaper_volume.setEnabled(True)
        self._loading_playback_settings = False
        self._refresh_personalize()
        self._refresh_cards()
        self._loaded_signature = self._load_signature()

    # ---------- 壁纸与图标 ----------
    def _on_wallpaper_volume_changed(self, value: int) -> None:
        self.wallpaper_volume_value.setText(f"{value}%")
        if not getattr(self, "_loading_playback_settings", False):
            self._playback_apply_timer.start()

    def _on_wallpaper_speed_changed(self, value: int) -> None:
        self.wallpaper_speed_value.setText(f"{value / 100:.2f}×")
        if getattr(self, "_loading_playback_settings", False):
            return
        blocker = QSignalBlocker(self.wallpaper_muted)
        self.wallpaper_muted.setChecked(True)
        self.wallpaper_volume.setEnabled(True)
        del blocker
        self._playback_apply_timer.start()

    def _apply_playback_controls(self, *_args) -> None:
        if getattr(self, "_loading_playback_settings", False):
            return
        settings = {
            "wallpaper_pause_blender": self.wallpaper_pause_blender.isChecked(),
            "wallpaper_refresh_rate": int(self.wallpaper_refresh.currentData() or 20),
            "wallpaper_muted": self.wallpaper_muted.isChecked(),
            "wallpaper_volume": self.wallpaper_volume.value(),
            "wallpaper_speed": self.wallpaper_speed.value() / 100.0,
            "wallpaper_pause_when_away": self.wallpaper_pause_away.isChecked(),
        }
        self.ctx.store.update_settings(settings)
        window = self.window
        if hasattr(window, "_update_wallpaper_playback_settings"):
            window._update_wallpaper_playback_settings()
        if hasattr(window, "_update_wallpaper_pause_reasons"):
            window._update_wallpaper_pause_reasons()

    def _refresh_wallpaper_previews(self) -> None:
        if not (self.isVisible() and self.view_stack.currentIndex() == 1
                and self._groups["theme"].isVisible()):
            return
        engine = getattr(self.window, "wallpaper", None)
        pixmap = engine.current_pixmap() if engine is not None else QPixmap()
        self.theme_preview.set_background(pixmap)
        self.card_preview.set_background(pixmap)

    def _on_wallpaper_frame(self) -> None:
        """壁纸新帧到达：实时刷新主题预览；小指示器仅在文件变化时重建。"""
        self._refresh_wallpaper_previews()
        wallpaper = getattr(self.window, "wallpaper", None)
        key = (wallpaper.kind(), wallpaper.path()) if wallpaper is not None else ("", "")
        if key != self._thumb_cache_key:
            self._refresh_indicator()

    def _refresh_indicator(self) -> None:
        """刷新“壁纸与图标”行里的小尺寸指示器和图标预览（不参与实时预览）。"""
        wallpaper = getattr(self.window, "wallpaper", None)
        if wallpaper is not None:
            thumb = wallpaper.thumbnail(QSize(110, 62))
            if thumb.isNull():
                self.wallpaper_thumb.setPixmap(QPixmap())
                self.wallpaper_thumb.setText("无")
                self.wallpaper_name.setText("未设置壁纸")
            else:
                self.wallpaper_thumb.setPixmap(thumb)
                self.wallpaper_thumb.setText("")
                kind = {"video": "视频", "gif": "动图", "image": "图片"}.get(
                    wallpaper.kind(), wallpaper.kind())
                self.wallpaper_name.setText(f"{kind} · {Path(wallpaper.path()).name}")
            self._thumb_cache_key = (wallpaper.kind(), wallpaper.path())
        else:
            self._thumb_cache_key = ("", "")
        icon_path = str(self.ctx.store.settings.get("app_icon_path") or "")
        if icon_path:
            icon = QIcon(icon_path)
            if not icon.isNull():
                self.icon_preview.setPixmap(icon.pixmap(40, 40))
                self.icon_name.setText(Path(icon_path).name)
                return
        self.icon_preview.setPixmap(QPixmap())
        self.icon_preview.setText("B")
        self.icon_name.setText("默认图标")

    def _refresh_personalize(self) -> None:
        """设置载入 / 对话框关闭后，一次性刷新所有指示器与预览。"""
        self._thumb_cache_key = ("", "")  # 强制重建指示器
        self._refresh_indicator()
        self._refresh_wallpaper_previews()

    def open_wallpaper_dialog(self) -> None:
        WallpaperDialog(self.window).exec()
        self._refresh_personalize()

    def open_icon_dialog(self) -> None:
        IconDialog(self.window).exec()
        self._refresh_personalize()

    def _sync_color_swatches(self) -> None:
        for button, value in ((self.bg_swatch, self.custom_bg_color),
                              (self.border_swatch, self.custom_border_color)):
            color = QColor(value) if value else QColor()
            if value and color.isValid():
                pixmap = QPixmap(14, 14)
                pixmap.fill(color)
                button.setIcon(QIcon(pixmap))
                button.setText(value.upper())
            else:
                button.setIcon(QIcon())
                button.setText("默认")

    def pick_bg_color(self) -> None:
        start = QColor(self.custom_bg_color) if self.custom_bg_color else QColor("#0d1422")
        color = QColorDialog.getColor(start, self, "选择界面底色")
        if color.isValid():
            self.custom_bg_color = color.name()
            self._sync_color_swatches()
            self._update_theme_preview()

    def pick_border_color(self) -> None:
        start = QColor(self.custom_border_color) if self.custom_border_color else QColor("#2c3f5a")
        color = QColorDialog.getColor(start, self, "选择边框色")
        if color.isValid():
            self.custom_border_color = color.name()
            self._sync_color_swatches()
            self._update_theme_preview()

    def reset_colors(self) -> None:
        self.custom_bg_color = ""
        self.custom_border_color = ""
        self._sync_color_swatches()
        self._update_theme_preview()

    def _update_theme_preview(self, *_args) -> None:
        """刷新示例与数值标签；真正写入设置在点击“保存设置”时执行。"""
        self.edge_highlight_value.setText(f"{self.edge_highlight.value()}%")
        self.card_radius_value.setText(f"{self.card_radius.value()} px")
        self.input_radius_value.setText(f"{self.input_radius.value()} px")
        self.border_opacity_value.setText(f"{self.border_opacity.value()}%")
        self.card_opacity_value.setText(f"{self.card_opacity.value()}%")
        self.chip_radius_value.setText(f"{self.chip_radius.value()} px")
        self.theme_preview.set_theme("glass", 72, self.liquid_check.isChecked(),
                                     self.custom_bg_color or None,
                                     self.custom_border_color or None,
                                     self.card_radius.value(), self.input_radius.value(),
                                     self._dropdown_radius_fixed, self.edge_highlight.value(),
                                     self.border_opacity.value(), self.chip_radius.value())
        self.card_preview.set_theme(card_radius=self.card_radius.value(),
                                    edge_highlight=self.edge_highlight.value(),
                                    border_opacity=self.border_opacity.value(),
                                    card_opacity=self.card_opacity.value())

    def fill_bridge_list(self) -> None:
        self.bridge_list.clear()
        for version in self.ctx.versions():
            installed = live_bridge.installed(version)
            running = live_bridge.is_running(version)
            instances = len(live_bridge.alive_instances(version)) if running else 0
            state = "已安装" if installed else "未安装"
            if running:
                state += f" · Blender 运行中（已连接 {instances} 个实例）" if instances else " · Blender 运行中（未连上）"
            self.bridge_list.addItem(f"Blender {version.version} · 桥接{state} · {version.exe}")

    def install_bridge_selected(self) -> None:
        versions = self._selected_versions()
        if not versions:
            QMessageBox.information(self, "未选择版本", "请先在列表中选中一个或多个 Blender 版本。")
            return
        messages = []
        for version in versions:
            ok, text = live_bridge.install(version)
            messages.append(("✓ " if ok else "✗ ") + f"Blender {version.version}：{text}")
        self.fill_bridge_list()
        QMessageBox.information(self, "实时桥接", "\n".join(messages))

    def remove_bridge_selected(self) -> None:
        versions = self._selected_versions()
        if not versions:
            QMessageBox.information(self, "未选择版本", "请先在列表中选中一个或多个 Blender 版本。")
            return
        if QMessageBox.question(self, "移除桥接",
                                f"将从 {len(versions)} 个版本的 startup 目录删除 bm_bridge.py。\n"
                                "删除后这些版本不再支持实时状态，只能显示已保存状态。继续吗？") != QMessageBox.Yes:
            return
        messages = []
        for version in versions:
            ok, text = live_bridge.remove(version)
            messages.append(("✓ " if ok else "✗ ") + f"Blender {version.version}：{text}")
        self.fill_bridge_list()
        QMessageBox.information(self, "实时桥接", "\n".join(messages))

    def _selected_versions(self) -> list:
        versions = self.ctx.versions()
        return [versions[row] for row in sorted({i.row() for i in self.bridge_list.selectedIndexes()})
                if 0 <= row < len(versions)]

    def open_bridge_dir(self) -> None:
        open_path(str(live_bridge.runtime_dir()))

    def open_snapshot_dir(self) -> None:
        root = prefs_backup.snapshot_root(self.ctx.store)
        root.mkdir(parents=True, exist_ok=True)
        open_path(str(root))

    def _list_values(self, widget: QListWidget) -> list[str]:
        return [widget.item(i).text() for i in range(widget.count())]

    def _remove_item(self, widget: QListWidget) -> None:
        for item in widget.selectedItems():
            widget.takeItem(widget.row(item))

    def add_scan_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择 Blender 安装扫描目录")
        if not path:
            return
        existing = self._list_values(self.scan_list)
        if path not in existing:
            self.scan_list.addItem(path)

    def add_addon_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择插件目录（scripts 或 addons）")
        if not path:
            return
        resolved = path
        p = Path(path)
        if p.name.lower() != "addons" and (p / "addons").is_dir():
            resolved = str(p / "addons")
        count = scan_root_quick(resolved)
        existing = self._list_values(self.addon_list)
        if resolved not in existing:
            self.addon_list.addItem(resolved)
        QMessageBox.information(self, "已添加", f"{resolved}\n识别到 {count} 个插件目录/文件。\n"
                                                "保存设置后生效。")

    def choose_backup_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择备份目录")
        if path:
            self.backup_edit.setText(path)

    def choose_log_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择日志目录")
        if path:
            self.log_edit.setText(path)

    def change_data_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择新的数据库目录")
        if not path:
            return
        if QMessageBox.question(
            self, "更改数据库位置",
            f"将 manager.json 复制到：\n{path}\n\n"
            "旧数据会保留在原目录，之后程序从新位置读取。继续吗？") != QMessageBox.Yes:
            return
        try:
            target = self.ctx.store.relocate(Path(path))
            self.ctx.store.update_settings({"data_dir": str(target.parent)})
            self.load()
            QMessageBox.information(self, "已切换", f"数据库位置：\n{target}")
        except Exception as exc:
            QMessageBox.critical(self, "切换失败", str(exc))

    def save(self) -> None:
        settings = {
            "scan_dirs": self._list_values(self.scan_list),
            "extra_addon_dirs": self._list_values(self.addon_list),
            "backup_dir": self.backup_edit.text().strip(),
            "log_dir": self.log_edit.text().strip(),
            "test_timeout": self.timeout_spin.value(),
            "test_concurrency": self.concurrency_spin.value(),
            "notify_on_test_finish": self.notify_check.isChecked(),
            "confirm_before_test": self.confirm_check.isChecked(),
            "theme": "glass",
            "liquid_glass": self.liquid_check.isChecked(),
            "edge_highlight": int(self.edge_highlight.value()),
            "card_radius": int(self.card_radius.value()),
            "input_radius": int(self.input_radius.value()),
            "dropdown_radius": 10,
            "border_opacity": int(self.border_opacity.value()),
            "card_opacity": int(self.card_opacity.value()),
            "custom_bg": self.custom_bg_color or "",
            "custom_border": self.custom_border_color or "",
            "version_chip_radius": self.chip_radius.value(),
            "version_bar_position": self.version_bar_position.currentData() or "top",
            "auto_install_bridge": self.bridge_auto.isChecked(),
            "prefs_autosave": self.prefs_autosave.isChecked(),
            "prefs_keep_count": int(self.prefs_keep.value()),
        }
        try:
            for path in (settings["backup_dir"], settings["log_dir"]):
                if path:
                    Path(path).mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            QMessageBox.warning(self, "目录不可用", f"{exc}\n\n请选择可写目录。")
            return
        if not settings["backup_dir"] or not settings["log_dir"]:
            QMessageBox.warning(self, "目录为空", "备份目录与日志目录不能为空。")
            return
        settings.update({
            "wallpaper_pause_blender": self.wallpaper_pause_blender.isChecked(),
            "wallpaper_refresh_rate": int(self.wallpaper_refresh.currentData() or 20),
            "wallpaper_muted": self.wallpaper_muted.isChecked(),
            "wallpaper_volume": self.wallpaper_volume.value(),
            "wallpaper_speed": self.wallpaper_speed.value() / 100.0,
            "wallpaper_pause_when_away": self.wallpaper_pause_away.isChecked(),
        })
        self.ctx.store.update_settings(settings)
        set_version_chip_radius(settings["version_chip_radius"])
        self.ctx.invalidate_addons()
        self.ctx.settingsChanged.emit()
        self.ctx.addonsChanged.emit()
        QMessageBox.information(self, "已保存", "设置已保存。")

    def reset(self) -> None:
        if QMessageBox.question(self, "恢复默认设置",
                                "恢复所有设置为默认值？\n版本登记、测试记录与备份记录不会被删除。") != QMessageBox.Yes:
            return
        self.ctx.store.update_settings(default_settings())
        set_version_chip_radius(int(default_settings().get("version_chip_radius", 8)))
        self.ctx.settingsChanged.emit()
        self.ctx.addonsChanged.emit()
        self.load()
        QMessageBox.information(self, "已恢复", "设置已恢复默认，请按需重新添加扫描目录。")
