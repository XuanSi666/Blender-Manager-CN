"""任务栏式常驻版本卡片栏。

版本卡片按“启动次数 → 最近使用时间”从高到低排列，选中卡片高亮；
卡片数量超出可用空间时支持滚轮横向滑动 / 滚动条翻看，启动按钮固定在卡片组末端：
- 栏位在上方 / 底部时：卡片横向排列，启动按钮在右侧；
- 栏位在右侧时：卡片纵向排列，启动按钮在下方。
“Blender 版本”和“设置中心”页不显示该栏（由主窗口控制）。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from app.context import AppContext
from app.models import BlenderVersion, format_time
from app.ui.theme import BASE

POSITIONS = ("top", "right", "bottom")
POSITION_LABELS = {"top": "上方", "right": "右侧", "bottom": "底部"}


def _chevron_icon(up: bool) -> QIcon:
    """绘制翻页箭头，避免依赖系统中是否存在 ▲ / ▼ 字形。"""
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor("#cfe6ff"))
    pen.setWidthF(1.8)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    points = ([QPointF(4, 10), QPointF(8, 6), QPointF(12, 10)] if up
              else [QPointF(4, 6), QPointF(8, 10), QPointF(12, 6)])
    painter.drawPolyline(QPolygonF(points))
    painter.end()
    return QIcon(pixmap)

CARD_WIDTH = 128
CARD_MIN_WIDTH = 116
CARD_HEIGHT = 74
CARD_HEIGHT_VERTICAL = 88
BAR_HEIGHT = 106
BAR_WIDTH = 176
CARD_SPACING = 8


class VersionCard(QFrame):
    """单个版本卡片：点击选中，双击直接启动。"""

    clicked = Signal(str)
    activated = Signal(str)

    def __init__(self, version: BlenderVersion, selected: bool,
                 usage: dict, vertical: bool = False):
        super().__init__()
        self._exe = version.exe
        self.setObjectName("versionBarCard")
        self.setProperty("selected", bool(selected))
        self.setCursor(Qt.PointingHandCursor)
        if vertical:
            self.setFixedHeight(CARD_HEIGHT_VERTICAL)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        else:
            self.setFixedHeight(CARD_HEIGHT)
            self.setFixedWidth(CARD_WIDTH)
            self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setMinimumWidth(CARD_MIN_WIDTH)
        try:
            count = int(usage.get("count", 0) or 0)
        except (TypeError, ValueError):
            count = 0
        try:
            last_used = float(usage.get("last_used", 0) or 0)
        except (TypeError, ValueError):
            last_used = 0.0
        self.setToolTip(
            f"Blender {version.version}\n{version.exe}\n"
            f"启动次数：{count}\n"
            f"最近使用：{format_time(last_used) if last_used else '尚未启动'}"
            + ("\n当前版本" if selected else ""))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(0)
        title = QLabel(version.version or "版本未知")
        title.setObjectName("versionBarCardTitle")
        title.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        title.setWordWrap(False)
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(title)
        usage_text = f"使用 {count} 次"
        if selected:
            usage_text = "当前 · " + usage_text
        subtitle = QLabel(usage_text)
        subtitle.setObjectName("versionBarCardSub")
        subtitle.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        subtitle.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(subtitle)
        detail = QLabel(f"最近 {format_time(last_used)[5:16]}" if last_used else "尚未启动")
        detail.setObjectName("versionBarCardDetail")
        detail.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(detail)
        layout.addStretch(1)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self._exe)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.activated.emit(self._exe)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class VersionBar(QFrame):
    """常驻版本卡片栏，由主窗口放在上方 / 右侧 / 底部。"""

    def __init__(self, ctx: AppContext, window):
        super().__init__(window)
        self.ctx = ctx
        self.window_ref = window
        self._position = "top"
        self._cards: list[VersionCard] = []
        self._empty_label: QLabel | None = None
        self.setObjectName("versionBar")
        self._cards_host = QWidget()
        self._cards_host.setObjectName("versionBarCards")
        self._cards_grid = QGridLayout(self._cards_host)
        self._cards_grid.setContentsMargins(0, 0, 0, 0)
        self._cards_grid.setSpacing(CARD_SPACING)
        self._cards_grid.setAlignment(Qt.AlignTop)
        self._scroll = QScrollArea()
        self._scroll.setObjectName("versionBarScroll")
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setWidget(self._cards_host)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.viewport().installEventFilter(self)
        self.launch_button = QPushButton("启动 Blender")
        self.launch_button.setObjectName("versionBarLaunch")
        self.launch_button.setCursor(Qt.PointingHandCursor)
        self.launch_button.setToolTip("启动当前选中的 Blender 版本")
        self.launch_button.clicked.connect(self._launch_current)
        self._pager = QWidget()
        pager_layout = QHBoxLayout(self._pager)
        pager_layout.setContentsMargins(0, 0, 0, 0)
        pager_layout.setSpacing(4)
        self._page_prev = QPushButton()
        self._page_prev.setObjectName("ghost")
        self._page_prev.setFixedSize(26, 22)
        self._page_prev.setIcon(_chevron_icon(True))
        self._page_prev.setIconSize(QSize(12, 12))
        self._page_prev.setToolTip("上一页版本")
        self._page_prev.clicked.connect(lambda: self._page_by(-1))
        self._page_next = QPushButton()
        self._page_next.setObjectName("ghost")
        self._page_next.setFixedSize(26, 22)
        self._page_next.setIcon(_chevron_icon(False))
        self._page_next.setIconSize(QSize(12, 12))
        self._page_next.setToolTip("下一页版本")
        self._page_next.clicked.connect(lambda: self._page_by(1))
        self._page_label = QLabel("")
        self._page_label.setObjectName("versionBarPage")
        self._page_label.setAlignment(Qt.AlignCenter)
        pager_layout.addWidget(self._page_prev)
        pager_layout.addWidget(self._page_label, 1)
        pager_layout.addWidget(self._page_next)
        self._pager.setFixedHeight(22)
        self._pager.hide()
        self._page_start = 0
        self._per_page = 1

        self._root = QGridLayout(self)
        self._root.setContentsMargins(10, 8, 10, 8)
        self._root.setSpacing(10)
        self._apply_geometry()
        self._apply_style()

        ctx.versionsChanged.connect(self.refresh)
        ctx.versionUsageChanged.connect(self.refresh)
        self.refresh()

    # ---------- 位置与尺寸 ----------
    @property
    def position(self) -> str:
        return self._position

    def set_position(self, position: str) -> None:
        position = str(position or "top")
        if position not in POSITIONS:
            position = "top"
        changed = position != self._position
        self._position = position
        self._apply_geometry()
        if changed:
            self._rebuild_cards()

    def _apply_geometry(self) -> None:
        grid = self._root
        for widget in (self._scroll, self._pager, self.launch_button):
            grid.removeWidget(widget)
        for row in range(4):
            grid.setRowStretch(row, 0)
        for column in range(4):
            grid.setColumnStretch(column, 0)
        if self._position == "right":
            self._cards_grid.setAlignment(Qt.Alignment())
            self.setFixedWidth(BAR_WIDTH)
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)
            self._scroll.setWidgetResizable(True)
            self._scroll.setViewportMargins(0, 0, 0, 0)
            self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            grid.addWidget(self._scroll, 0, 0, 1, 2)
            grid.setRowStretch(0, 1)
            grid.addWidget(self._pager, 1, 0, 1, 2)
            grid.addWidget(self.launch_button, 2, 0, 1, 2)
            self.launch_button.setMinimumWidth(0)
            self.launch_button.setMaximumWidth(16777215)
            self.launch_button.setMinimumHeight(44)
            self.launch_button.setMaximumHeight(48)
        else:
            self._pager.hide()
            self._cards_grid.setAlignment(Qt.AlignTop)
            self.setFixedHeight(BAR_HEIGHT)
            self.setMinimumWidth(0)
            self.setMaximumWidth(16777215)
            self._scroll.setWidgetResizable(False)
            # 卡片与横向滚动条之间留出间距，避免滑块紧贴版本卡片
            self._scroll.setViewportMargins(0, 0, 0, 6)
            self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            grid.addWidget(self._scroll, 0, 0)
            grid.setColumnStretch(0, 1)
            grid.addWidget(self.launch_button, 0, 1, Qt.AlignTop)
            self.launch_button.setFixedSize(150, CARD_HEIGHT)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._position == "right":
            self._apply_vertical_page()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        """滚轮：横向栏左右滑动，右侧栏按页翻看。"""
        if watched is self._scroll.viewport() and event.type() == QEvent.Wheel:
            delta = event.angleDelta().y() or event.angleDelta().x()
            if self._position != "right":
                bar = self._scroll.horizontalScrollBar()
                bar.setValue(bar.value() - delta)
            else:
                self._page_by(1 if delta < 0 else -1)
            return True
        return super().eventFilter(watched, event)

    def _page_by(self, direction: int) -> None:
        if self._position != "right" or not self._cards:
            return
        pages = max(1, (len(self._cards) + self._per_page - 1) // self._per_page)
        current = min(pages - 1, self._page_start // max(1, self._per_page))
        target = max(0, min(pages - 1, current + direction))
        self._page_start = target * self._per_page
        self._apply_vertical_page()

    def _apply_vertical_page(self) -> None:
        """右侧栏按整张卡片分页显示，避免底部出现被截断的半张卡片。"""
        if self._position != "right":
            return
        if not self._cards:
            self._pager.hide()
            return
        # 预留上下边距、分页条与启动按钮占用的高度
        available = self.height() - 16 - 20 - 22 - 46
        per_page = max(1, (max(0, available) + CARD_SPACING)
                       // (CARD_HEIGHT_VERTICAL + CARD_SPACING))
        per_page = min(per_page, len(self._cards))
        pages = max(1, (len(self._cards) + per_page - 1) // per_page)
        self._per_page = per_page
        page = min(pages - 1, self._page_start // per_page)
        self._page_start = page * per_page
        # 卡片高度固定，不随剩余空位或版本数量变化，统一从顶部向下排列
        self._cards_grid.setAlignment(Qt.AlignTop)
        for index, card in enumerate(self._cards):
            visible = page * per_page <= index < (page + 1) * per_page
            card.setVisible(visible)
            self._cards_grid.setRowStretch(index, 0)
        self._pager.setVisible(pages > 1)
        self._page_label.setText(f"{page + 1} / {pages}")
        self._page_prev.setEnabled(page > 0)
        self._page_next.setEnabled(page < pages - 1)

    # ---------- 数据 ----------
    def refresh(self) -> None:
        self._rebuild_cards()

    def _clear_cards(self) -> None:
        while self._cards_grid.count():
            item = self._cards_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        for row in range(self._cards_grid.rowCount()):
            self._cards_grid.setRowStretch(row, 0)
        self._cards = []
        self._empty_label = None

    def _rebuild_cards(self) -> None:
        self._clear_cards()
        versions = self.ctx.sorted_versions()
        current = self.ctx.current_version()
        current_exe = current.exe.lower() if current else ""
        usage = self.ctx.usage_map()
        vertical = self._position == "right"
        if not versions:
            hint = QLabel("尚未添加 Blender 版本\n请到“Blender 版本”页添加")
            hint.setObjectName("versionBarEmpty")
            hint.setAlignment(Qt.AlignCenter)
            hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            self._cards_grid.addWidget(hint, 0, 0)
            self._empty_label = hint
            if vertical:
                self._cards_host.setFixedSize(max(120, self.width() - 24), 180)
            else:
                self._cards_host.setFixedSize(max(260, self.width() - 170), CARD_HEIGHT)
            self._pager.hide()
            self.launch_button.setEnabled(False)
            return
        for index, version in enumerate(versions):
            card = VersionCard(version, version.exe.lower() == current_exe,
                               usage.get(version.exe.lower(), {}), vertical)
            card.clicked.connect(self._select)
            card.activated.connect(self._launch_exe)
            if vertical:
                self._cards_grid.addWidget(card, index, 0)
            else:
                self._cards_grid.addWidget(card, 0, index)
            self._cards.append(card)
        if vertical:
            self._cards_host.setMinimumSize(0, 0)
            self._cards_host.setMaximumSize(16777215, 16777215)
            self._page_start = 0
            self._apply_vertical_page()
            self._adapt_vertical_width()
        else:
            width = len(versions) * CARD_WIDTH + (len(versions) - 1) * CARD_SPACING
            self._cards_host.setFixedSize(max(1, width), CARD_HEIGHT)
            self._scroll.horizontalScrollBar().setValue(0)
        self.launch_button.setEnabled(bool(current))

    def _adapt_vertical_width(self) -> None:
        """右侧栏宽度按版本卡片内容自适应，启动按钮跟随同一宽度。"""
        if self._position != "right":
            return
        if not self._cards:
            self.setFixedWidth(BAR_WIDTH)
            return
        hint = max(card.sizeHint().width() for card in self._cards)
        self.setFixedWidth(max(176, min(220, hint + 22)))

    # ---------- 交互 ----------
    def _select(self, exe: str) -> None:
        if not exe:
            return
        self.ctx.set_current_version(exe)
        self.window_ref.sync_version_combo()
        self.window_ref.refresh_current()

    def _launch_current(self) -> None:
        version = self.ctx.current_version()
        if version is not None:
            self._launch_exe(version.exe)

    def _launch_exe(self, exe: str) -> None:
        launch = getattr(self.window_ref, "launch_version", None)
        if callable(launch):
            launch(exe)

    # ---------- 样式 ----------
    def _apply_style(self) -> None:
        c = BASE["glass"]
        self.setStyleSheet(f"""
            QFrame#versionBar {{
                background: rgba(20, 32, 48, 0.62);
                border: 1px solid rgba(255, 255, 255, 0.12);
                border-radius: 14px;
            }}
            QFrame#versionBarCard {{
                background: rgba(85, 169, 255, 0.16);
                border: 1px solid rgba(85, 169, 255, 0.38);
                border-radius: 10px;
            }}
            QFrame#versionBarCard:hover {{
                background: rgba(85, 169, 255, 0.30);
                border: 1px solid rgba(140, 205, 255, 0.75);
            }}
            QFrame#versionBarCard[selected="true"] {{
                background: rgba(85, 169, 255, 0.52);
                border: 2px solid #9dd2ff;
            }}
            QScrollArea#versionBarScroll {{
                background: transparent;
                border: none;
            }}
            QScrollArea#versionBarScroll > QWidget > QWidget {{
                background: transparent;
            }}
            QScrollBar:horizontal {{
                background: transparent;
                height: 8px;
                margin: 0;
            }}
            QScrollBar::handle:horizontal {{
                background: rgba(140, 205, 255, 0.45);
                border-radius: 4px;
                min-width: 32px;
            }}
            QScrollBar::handle:horizontal:hover {{
                background: rgba(140, 205, 255, 0.70);
            }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
                background: transparent;
                width: 0;
            }}
            QScrollBar:vertical {{
                background: transparent;
                width: 8px;
                margin: 0;
            }}
            QScrollBar::handle:vertical {{
                background: rgba(140, 205, 255, 0.45);
                border-radius: 4px;
                min-height: 32px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: rgba(140, 205, 255, 0.70);
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: transparent;
                height: 0;
            }}
            QLabel#versionBarCardTitle {{
                color: {c['title']};
                background: transparent;
                border: none;
                font-size: 10.5pt;
                font-weight: 650;
            }}
            QLabel#versionBarCardSub {{
                color: {c['muted']};
                background: transparent;
                border: none;
                font-size: 8.2pt;
            }}
            QLabel#versionBarCardDetail {{
                color: rgba(157, 210, 255, 0.78);
                background: transparent;
                border: none;
                font-size: 7.6pt;
            }}
            QLabel#versionBarPage {{
                color: {c['muted']};
                background: transparent;
                font-size: 8.5pt;
            }}
            QLabel#versionBarEmpty {{
                color: {c['muted']};
                background: transparent;
                font-size: 9pt;
            }}
            QPushButton#versionBarLaunch {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #3b82f6, stop:1 #7c6cf5);
                color: #ffffff;
                border: none;
                border-radius: 10px;
                font-size: 10pt;
                font-weight: 600;
            }}
            QPushButton#versionBarLaunch:hover {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #4f92ff, stop:1 #8f7fff);
            }}
            QPushButton#versionBarLaunch:pressed {{
                background: #356fe0;
            }}
            QPushButton#versionBarLaunch:disabled {{
                background: rgba(120, 140, 170, 0.22);
                color: rgba(220, 230, 245, 0.55);
            }}
        """)