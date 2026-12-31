"""通用界面组件与辅助函数。"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Iterable

from PySide6.QtCore import QEvent, QItemSelection, QItemSelectionModel, QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPalette, QRegion
from PySide6.QtWidgets import (QAbstractItemView, QComboBox as QtComboBox, QDialog, QDialogButtonBox, QFrame,
                               QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QListWidget, QPlainTextEdit, QPushButton, QStyle,
                               QStyledItemDelegate, QStyleOptionViewItem, QTableWidget, QTableWidgetItem,
                               QTreeWidget, QVBoxLayout, QWidget)

from app.models import STATUS_COLORS, STATUS_LABELS
from app.ui.message_box import QMessageBox


class QComboBox(QtComboBox):
    """统一使用深空玻璃弹出层的下拉框。

    QComboBox 的下拉列表其实是一层独立的顶层窗口（QComboBoxPrivateContainer）。
    如果只在 QSS 里设置半透明背景，窗口首次显示时可能先按系统默认底色绘制一帧，
    表现为“先黑一下再变透明”。这里在构造阶段就显式关闭系统背景，
    并在每次 showPopup 前再次确认透明属性，保证首帧就是玻璃面板。
    """

    def __init__(self, parent=None, card_popup: bool = False):
        super().__init__(parent)
        self._card_popup = bool(card_popup)
        self._suppress_until = 0.0
        self._prepare_popup()

    def _prepare_popup(self) -> None:
        view = self.view()
        view.setObjectName("comboPopupView")
        view.setFrameShape(QFrame.NoFrame)
        view.setAutoFillBackground(False)
        # 列表本体（QListView）的玻璃背景由 theme.py 的 QSS 绘制。
        # 注意：QAbstractItemView 的背景实际画在 viewport 上，
        # 因此这里不能给 view / viewport 设置 WA_TranslucentBackground，
        # 否则 viewport 不再绘制背景，弹层会变成整片黑色。
        viewport = view.viewport()
        viewport.setObjectName("comboPopupViewport")
        viewport.setAutoFillBackground(False)

        popup = view.window()
        if popup is not None and popup is not self:
            popup.setObjectName("comboPopup")
            popup.setAutoFillBackground(False)
            # 去掉系统投影，避免半透明弹层边缘出现一圈突兀的黑色阴影
            if not popup.isVisible():
                popup.setWindowFlags(popup.windowFlags() | Qt.NoDropShadowWindowHint)
            popup.setAttribute(Qt.WA_TranslucentBackground, True)
            popup.setAttribute(Qt.WA_NoSystemBackground, True)
            # 调色板兜底：即使 QSS 尚未生效，窗口底色也不会是纯黑。
            palette = popup.palette()
            for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive,
                          QPalette.ColorGroup.Disabled):
                palette.setColor(group, QPalette.ColorRole.Window, QColor(0, 0, 0, 0))
                palette.setColor(group, QPalette.ColorRole.Base, QColor(0, 0, 0, 0))
            popup.setPalette(palette)
            # 不要在弹出容器上设置局部 styleSheet：
            # 局部样式表会覆盖全局深空玻璃规则，导致列表退回系统黑色底。
            # 容器透明由 theme.py 中的 QFrame#comboPopup 规则统一控制。
            # 提前创建原生窗口，避免第一次弹出时才创建导致闪黑。
            popup.winId()

    def _apply_popup_mask(self) -> None:
        """把下拉列表的 viewport 裁成圆角，去掉弹层四角的直角底色。"""
        try:
            from app.ui.theme import current_dropdown_radius
            viewport = self.view().viewport()
            radius = max(0, min(20, int(current_dropdown_radius())))
            if radius <= 0:
                viewport.clearMask()
                return
            rect = QRectF(viewport.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            path = QPainterPath()
            path.addRoundedRect(rect, radius, radius)
            viewport.setMask(QRegion(path.toFillPolygon().toPolygon()))
        except Exception:
            pass

    def showPopup(self) -> None:  # noqa: N802
        if not self._card_popup:
            # 普通下拉框沿用原生主题弹层
            self._prepare_popup()
            self._apply_popup_mask()
            super().showPopup()
            return
        # 版本选择框：使用深空玻璃卡片列表，再次点击同一框即关闭
        if time.monotonic() < self._suppress_until:
            # 刚刚因点击版本框而关闭，忽略这次被转发回来的点击
            self._suppress_until = 0.0
            return
        active = QComboBox._active_popup
        if active is not None and active.combo() is self and active.isVisible():
            active.close()
            return
        if active is not None:
            active.close()
        popup = VersionCardPopup(self)
        QComboBox._active_popup = popup
        popup.show_near(self)

    _active_popup: "VersionCardPopup | None" = None


def format_bytes(size: int) -> str:
    size = int(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def open_path(path: str) -> None:
    p = Path(path)
    if not p.exists():
        QMessageBox.warning(None, "路径不存在", f"文件或目录不存在：\n{path}")
        return
    try:
        if os.name == "nt":
            os.startfile(str(p))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(p)])
    except Exception as exc:
        QMessageBox.warning(None, "无法打开", str(exc))


def reveal_folder(path: str) -> None:
    p = Path(path)
    folder = p if p.is_dir() else p.parent
    open_path(str(folder))


def copy_text(text: str) -> None:
    QGuiApplication.clipboard().setText(text)


def nav_icon(kind: str) -> QIcon:
    """绘制侧边栏用的线性图标（统一 20px、1.5px 描边，不依赖外部图片）。"""
    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtGui import QIcon, QPainter, QPen, QPixmap

    def draw(color: str) -> QPixmap:
        pixmap = QPixmap(20, 20)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(color))
        pen.setWidthF(1.5)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        if kind == "home":
            painter.drawPolyline([QPointF(3, 9), QPointF(10, 3), QPointF(17, 9)])
            painter.drawPolyline([QPointF(5, 8.5), QPointF(5, 16.5), QPointF(15, 16.5),
                                  QPointF(15, 8.5)])
        elif kind == "versions":
            painter.drawRoundedRect(QRectF(3, 3.5, 14, 5), 1.5, 1.5)
            painter.drawRoundedRect(QRectF(3, 11.5, 14, 5), 1.5, 1.5)
        elif kind == "addons":
            for x in (3, 11):
                for y in (3, 11):
                    painter.drawRoundedRect(QRectF(x, y, 6, 6), 1.5, 1.5)
        elif kind == "install":
            painter.drawLine(QPointF(10, 3), QPointF(10, 12))
            painter.drawPolyline([QPointF(6, 8.5), QPointF(10, 12.5), QPointF(14, 8.5)])
            painter.drawLine(QPointF(4, 16.5), QPointF(16, 16.5))
        elif kind == "matrix":
            for index, y in enumerate((5, 10, 15)):
                painter.drawLine(QPointF(3, y), QPointF(17, y))
                painter.drawEllipse(QPointF(7 + index * 3, y), 1.8, 1.8)
        elif kind == "backup":
            painter.drawRoundedRect(QRectF(3, 7, 14, 9.5), 1.5, 1.5)
            painter.drawLine(QPointF(3, 7), QPointF(17, 7))
            painter.drawPolyline([QPointF(8, 4), QPointF(8, 7), QPointF(12, 7), QPointF(12, 4)])
        else:  # settings：三档滑杆
            for y, knob in ((5.5, 13), (10, 7), (14.5, 14)):
                painter.drawLine(QPointF(3, y), QPointF(17, y))
                painter.setBrush(QColor(color))
                painter.drawEllipse(QPointF(knob, y), 2.2, 2.2)
                painter.setBrush(Qt.NoBrush)
        painter.end()
        return pixmap

    icon = QIcon()
    icon.addPixmap(draw("#a8bfd8"), QIcon.Normal)
    icon.addPixmap(draw("#9dd2ff"), QIcon.Selected)
    return icon


class MetricCard(QFrame):
    def __init__(self, title: str, detail: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(2)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("cardTitle")
        self.value_label = QLabel("0")
        self.value_label.setObjectName("metric")
        self.detail_label = QLabel(detail)
        self.detail_label.setObjectName("cardDetail")
        self.detail_label.setWordWrap(True)
        layout.addWidget(self.title_label)
        layout.addWidget(self.value_label)
        layout.addWidget(self.detail_label)

    def set_value(self, value: str, detail: str | None = None) -> None:
        self.value_label.setText(str(value))
        if detail is not None:
            self.detail_label.setText(detail)


class SectionTitle(QLabel):
    def __init__(self, text: str):
        super().__init__(text)
        self.setObjectName("section")


def muted(text: str, wrap: bool = True) -> QLabel:
    label = QLabel(text)
    label.setObjectName("muted")
    label.setWordWrap(wrap)
    return label


class RoundedClipFilter(QObject):
    """按当前卡片圆角裁剪表格 / 列表内容，避免直角色块从圆角处露出。

    只裁剪滚动区域内部，不裁剪滚动条，防止圆角设置把滑块切掉。
    """

    def __init__(self, widget: QWidget, radius: int | None = None):
        super().__init__(widget)
        self._widget = widget
        self._target = widget.viewport() if hasattr(widget, "viewport") else widget
        self._radius = radius
        self._target.installEventFilter(self)
        widget.installEventFilter(self)
        self.apply()

    def apply(self) -> None:
        radius = self._radius
        if radius is None:
            from app.ui.theme import current_card_radius
            radius = current_card_radius()
        radius = max(0, min(24, int(radius)))
        if radius <= 0:
            self._target.clearMask()
            return
        # 表头和滚动条都是外框内部的直线分隔。仅裁切真正贴着外框的角，
        # 避免首行在表头下方再次被裁成圆角。以视口原点定位，不偏移一像素。
        rect = QRectF(self._widget.rect()).adjusted(1, 1, -1, -1)
        pos = self._target.mapTo(self._widget, self._target.rect().topLeft())
        rect.translate(-pos.x(), -pos.y())
        path = QPainterPath()
        radius = max(0, radius - 1)
        path.addRoundedRect(rect, radius, radius)
        self._target.setMask(QRegion(path.toFillPolygon().toPolygon()))

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj in (self._target, self._widget) and event.type() in (
                QEvent.Resize, QEvent.Move, QEvent.Show, QEvent.StyleChange):
            self.apply()
        return False


def enable_rounded_clip(widget: QWidget, radius: int | None = None) -> RoundedClipFilter:
    """给控件安装（或更新）圆角裁剪；radius 为空时跟随设置中心的卡片圆角。"""
    holder = getattr(widget, "_rounded_clip", None)
    if holder is None:
        holder = RoundedClipFilter(widget, radius)
        widget._rounded_clip = holder
    else:
        holder._radius = radius
        holder.apply()
    return holder


def refresh_rounded_clips(root: QWidget) -> None:
    """主题圆角变化后，统一刷新所有表格 / 列表的裁剪区域。"""
    for widget in root.findChildren(QWidget):
        if isinstance(widget, (QTableWidget, QListWidget, QTreeWidget)):
            if widget.objectName() == "nav":
                continue
            enable_rounded_clip(widget)


def setup_table(table: QTableWidget, stretch_last: bool = True, row_height: int = 34) -> None:
    table.setAlternatingRowColors(True)
    table.viewport().setAutoFillBackground(False)
    table.setShowGrid(True)
    table.setSortingEnabled(False)
    table.horizontalHeader().setMinimumHeight(max(34, row_height))
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.ExtendedSelection)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(row_height)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeToContents)
    header.setStretchLastSection(stretch_last)
    table.setWordWrap(False)
    enable_rounded_clip(table)


def adaptive_columns(table: QTableWidget, specs, padding: int = 18,
                     remeasure: bool = False) -> None:
    """按窗口宽度自适应分配列宽。

    specs 为 (列号, 最小宽度, 最大宽度, 固定宽度或 None)：
    - 固定列始终使用固定宽度；
    - 文字列先按表头和当前内容计算所需宽度；
    - 空间足够时先补足被截断的文字列，再把余量平均分给文字列；
    - 空间不足时按所需宽度比例压缩，但不低于最小宽度，必要时横向滚动。
    """
    header = table.horizontalHeader()
    available = table.viewport().width() - 2
    if table.columnCount() == 0:
        return
    spec_map = {int(item[0]): item for item in specs}
    cache = getattr(table, "_adaptive_needed", None)
    if remeasure or cache is None:
        metrics = table.fontMetrics()
        cache = {}
        for col, min_width, max_width, fixed in specs:
            if fixed is not None:
                cache[col] = int(fixed)
                continue
            text_width = 0
            header_item = table.horizontalHeaderItem(col)
            if header_item is not None:
                text_width = metrics.horizontalAdvance(header_item.text())
            for row in range(table.rowCount()):
                cell = table.item(row, col)
                if cell is not None:
                    text_width = max(text_width, metrics.horizontalAdvance(cell.text()))
            cache[col] = max(int(min_width), min(int(max_width), text_width + padding))
        table._adaptive_needed = cache
    if available <= 0:
        return

    text_columns = [(int(col), int(min_width), int(max_width))
                    for col, min_width, max_width, fixed in specs if fixed is None]
    fixed_total = sum(header.sectionSize(col) for col in range(table.columnCount())
                      if col not in spec_map)
    fixed_total += sum(int(item[3]) for item in specs if item[3] is not None)
    available_text = max(0, available - fixed_total)

    needs = {col: cache.get(col, min_width) for col, min_width, _ in text_columns}
    min_total = sum(min_width for _, min_width, _ in text_columns)
    need_total = sum(needs.values())
    widths: dict[int, int] = {}
    if need_total <= available_text:
        widths.update(needs)
        extra = available_text - need_total
        share, remainder = divmod(extra, max(1, len(text_columns)))
        for index, (col, _, _) in enumerate(text_columns):
            widths[col] += share + (1 if index < remainder else 0)
    elif min_total >= available_text:
        widths.update({col: min_width for col, min_width, _ in text_columns})
    else:
        spare = available_text - min_total
        weights = {col: max(1, needs[col] - min_width)
                   for col, min_width, _ in text_columns}
        weight_total = sum(weights.values())
        for col, min_width, _ in text_columns:
            widths[col] = min_width + int(spare * weights[col] / weight_total)
        leftover = available_text - sum(widths.values())
        for col, _, _ in sorted(text_columns, key=lambda item: needs[item[0]], reverse=True):
            if leftover <= 0:
                break
            widths[col] += 1
            leftover -= 1

    header.setStretchLastSection(False)
    for col, min_width, max_width, fixed in specs:
        col = int(col)
        header.setSectionResizeMode(
            col, QHeaderView.Fixed if fixed is not None else QHeaderView.Interactive)
        header.resizeSection(col, int(fixed) if fixed is not None
                             else widths.get(col, int(min_width)))


class _AdaptiveSizer(QObject):
    """在表格视口尺寸变化后重新分配列宽，避免页面布局尚未完成时算错宽度。"""

    def __init__(self, table: QTableWidget):
        super().__init__(table)
        self.table = table
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(0)
        self.timer.timeout.connect(self.apply)

    def apply(self) -> None:
        specs = getattr(self.table, "_adaptive_specs", None)
        if specs:
            adaptive_columns(self.table, specs)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Resize:
            self.timer.start()
        return False


def install_adaptive_columns(table: QTableWidget, specs, remeasure: bool = False) -> None:
    """安装列宽自适应监听，并在当前尺寸下立即计算一次。"""
    table._adaptive_specs = specs
    sizer = getattr(table, "_adaptive_sizer", None)
    if sizer is None:
        sizer = _AdaptiveSizer(table)
        table._adaptive_sizer = sizer
        table.viewport().installEventFilter(sizer)
    adaptive_columns(table, specs, remeasure=remeasure)


class PluginTable(QTableWidget):
    """勾选时同步整行选择。普通行点击仍可浏览，不改动待检测集合。"""

    def __init__(self, rows, columns):
        super().__init__(rows, columns)
        self.setObjectName("pluginTable")
        self._bulk_checking = False
        self.model().dataChanged.connect(self._check_changed)
        self.setItemDelegate(NoFocusDelegate(self))

    def _check_changed(self, first, last, roles):
        if self._bulk_checking or first.column() != 0 or Qt.CheckStateRole not in roles:
            return
        selection = self.selectionModel()
        selection.setCurrentIndex(first, QItemSelectionModel.NoUpdate)
        self.sync_checked_rows()

    def sync_checked_rows(self):
        selected = QItemSelection()
        for row in range(self.rowCount()):
            check = self.item(row, 0)
            if check and check.checkState() == Qt.Checked:
                selected.select(self.model().index(row, 0), self.model().index(row, self.columnCount()-1))
        self.selectionModel().select(selected, QItemSelectionModel.ClearAndSelect)

    def check_all(self, checked):
        self._bulk_checking = True
        try:
            state = Qt.Checked if checked else Qt.Unchecked
            for row in range(self.rowCount()):
                item = self.item(row, 0)
                if item and item.flags() & Qt.ItemIsUserCheckable:
                    item.setCheckState(state)
        finally:
            self._bulk_checking = False
            self.sync_checked_rows()


class NoFocusDelegate(QStyledItemDelegate):
    """保留主题的行高亮，显式设色的状态文字单独绘制，避免被选中态样式改成白色。"""

    def paint(self, painter, option, index) -> None:
        opt = QStyleOptionViewItem(option)
        opt.state &= ~QStyle.State_HasFocus
        foreground = index.data(Qt.ForegroundRole) if opt.state & QStyle.State_Selected else None
        if foreground is None:
            super().paint(painter, opt, index)
            return
        self.initStyleOption(opt, index)
        style = opt.widget.style()
        rect = style.subElementRect(QStyle.SE_ItemViewItemText, opt, opt.widget)
        text = opt.fontMetrics.elidedText(opt.text, opt.textElideMode, max(0, rect.width()-4))
        opt.text = ""
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        painter.save()
        painter.setFont(opt.font)
        painter.setPen(foreground.color())
        painter.drawText(rect.adjusted(2, 0, -2, 0), opt.displayAlignment, text)
        painter.restore()


def make_item(text: str, color: str | None = None, tooltip: str = "", align=None) -> QTableWidgetItem:
    item = QTableWidgetItem(str(text))
    if color:
        item.setForeground(QColor(color))
    if tooltip:
        item.setToolTip(tooltip)
    if align is not None:
        item.setTextAlignment(align)
    return item


def status_item(label: str, color: str) -> QTableWidgetItem:
    item = QTableWidgetItem(label)
    item.setForeground(QColor(color))
    return item


def status_label_style(status: str) -> tuple[str, str]:
    color = STATUS_COLORS.get(status, STATUS_COLORS["untested"])
    text = STATUS_LABELS.get(status, "未测试")
    return text, color


def _rgba(hex_color: str, alpha: float) -> str:
    text = str(hex_color or "").lstrip("#")
    if len(text) != 6:
        return f"rgba(130,186,255,{alpha})"
    try:
        r, g, b = int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    except ValueError:
        return f"rgba(130,186,255,{alpha})"
    return f"rgba({r},{g},{b},{alpha})"


class ClickableLabel(QLabel):
    """可点击的标签，用于多版本彩色版本标识。"""

    clicked = Signal()

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


_CHIP_RADIUS = 8


def set_version_chip_radius(radius: int) -> None:
    """设置版本标识的圆角半径（0~24 像素），由设置中心“应用”后调用。"""
    global _CHIP_RADIUS
    try:
        value = int(radius)
    except (TypeError, ValueError):
        value = 8
    _CHIP_RADIUS = max(0, min(24, value))


def version_chip_radius() -> int:
    return _CHIP_RADIUS


def _chip_padding(radius: int) -> tuple[int, int]:
    """小圆角时紧贴数字，圆角越大标识整体越长越高。

    最小值只留 2px 横向内边距，做出“包裹数字”的紧凑效果；
    随圆角增大再逐步加宽，保证无极调节时标识本身明显变化。
    """
    pad_x = 2 + max(0, radius) * 2 // 5
    pad_y = max(0, radius) // 12
    return pad_x, pad_y


def version_chip(text: str, color: str, tooltip: str = "",
                 radius: int | None = None) -> ClickableLabel:
    """生成一个带颜色边框的版本标识，例如绿色 4.5、黄色 4.2、红色 3.6、灰色 5.0。"""
    chip = ClickableLabel(str(text))
    chip.setToolTip(tooltip)
    chip.setCursor(Qt.PointingHandCursor)
    chip.setAlignment(Qt.AlignCenter)
    style_version_chip(chip, color, radius)
    return chip


def style_version_chip(chip: QLabel, color: str, radius: int | None = None) -> None:
    """允许主题预览在原控件上更新版本标识。"""
    corner = _CHIP_RADIUS if radius is None else max(0, min(24, int(radius)))
    pad_x, pad_y = _chip_padding(corner)
    corner = min(corner, 9 + pad_y)
    chip.setStyleSheet(
        f"QLabel {{ background:{_rgba(color, 0.16)}; color:{color};"
        f" border:1px solid {color}; border-radius:{corner}px;"
        f" padding:{pad_y}px {pad_x}px; font-size:9pt; font-weight:600; }}"
        f"QLabel:hover {{ background:{_rgba(color, 0.34)}; }}"
    )


class ThemedDialog(QDialog):
    """与主窗口共享图标、壁纸和玻璃环境光的二级窗口。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("themedDialog")
        owner = getattr(parent, "window", None) if parent is not None else None
        if isinstance(owner, QWidget):
            main = owner
        elif callable(owner):
            main = owner()
        else:
            main = None
        self._theme_owner = main
        # 二级窗口里再打开的窗口（例如快照预览）：父级是另一个 ThemedDialog，
        # 它自身没有 backdrop，需要沿 _theme_owner 找到主窗口，才能套用玻璃背景。
        if main is not None and not hasattr(main, "backdrop"):
            inherited = getattr(main, "_theme_owner", None)
            if isinstance(inherited, QWidget):
                main = inherited
                self._theme_owner = main
        # 仅内部卡片叠加透明色。对话框始终保留独立的不透明底层。
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        self.setSizeGripEnabled(True)
        self._build_dialog_titlebar()
        self.set_brand_icon(main.windowIcon() if main is not None else self.windowIcon())
        wallpaper = getattr(main, "wallpaper", None)
        if wallpaper is not None:
            wallpaper.frameChanged.connect(self.update)

    def set_brand_icon(self, icon):
        self.setWindowIcon(icon)
        self._brand.setPixmap(icon.pixmap(self._brand.size(), self.devicePixelRatioF()))

    def _build_dialog_titlebar(self):
        self._dialog_titlebar = QFrame(self)
        self._dialog_titlebar.setObjectName("dialogTitlebar")
        row = QHBoxLayout(self._dialog_titlebar)
        row.setContentsMargins(12, 0, 8, 0)
        row.setSpacing(8)
        self._brand = QLabel(self._dialog_titlebar)
        self._brand.setFixedSize(24, 24)
        row.addWidget(self._brand)
        self._dialog_titlebar.setFixedHeight(36)
        self._dialog_titlebar.setToolTip("拖动移动窗口，双击最大化或还原")
        title = QLabel(self.windowTitle(), self._dialog_titlebar)
        title.setObjectName("dialogTitle")
        title.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._brand.setAttribute(Qt.WA_TransparentForMouseEvents)
        row.addWidget(title, 1)
        close = QPushButton("×", self._dialog_titlebar)
        close.setObjectName("dialogClose")
        close.setToolTip("关闭")
        close.setFixedSize(32, 28)
        close.setAutoDefault(False)
        close.clicked.connect(self.reject)
        row.addWidget(close)
        self._dialog_title_label = title
        self._dialog_titlebar.installEventFilter(self)
        self._drag_position = None

    def setWindowTitle(self, title: str) -> None:
        super().setWindowTitle(title)
        label = getattr(self, "_dialog_title_label", None)
        if label is not None:
            label.setText(title)

    def eventFilter(self, watched, event):  # noqa: N802
        if watched is getattr(self, "_dialog_titlebar", None):
            if event.type() == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
                self.showNormal() if self.isMaximized() else self.showMaximized()
                return True
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                handle = self.windowHandle()
                if handle and handle.startSystemMove():
                    self._drag_position = None
                    return True
                self._drag_position = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                return True
            if event.type() == QEvent.MouseMove and event.buttons() & Qt.LeftButton and self._drag_position is not None:
                self.move(event.globalPosition().toPoint() - self._drag_position)
                return True
        return super().eventFilter(watched, event)

    def showEvent(self, event):  # noqa: N802
        layout = self.layout()
        if layout is not None and layout.indexOf(self._dialog_titlebar) < 0:
            layout.insertWidget(0, self._dialog_titlebar)
            from app.ui.window_effects import apply_window_effects
            apply_window_effects(self, False)
        super().showEvent(event)

    def paintEvent(self, event):  # noqa: N802
        backdrop = getattr(self._theme_owner, "backdrop", None)
        if backdrop is None:
            return super().paintEvent(event)
        painter = QPainter(self)
        rect = self.rect()
        color = QColor(backdrop._bg)
        color.setAlpha(255)
        painter.fillRect(rect, color)
        wallpaper = backdrop.wallpaper
        if wallpaper is not None and wallpaper.is_active():
            pixmap = wallpaper.current_pixmap()
            if not pixmap.isNull():
                size = pixmap.size().scaled(rect.size(), Qt.KeepAspectRatioByExpanding)
                painter.setRenderHint(QPainter.SmoothPixmapTransform)
                painter.drawPixmap((rect.width() - size.width()) // 2,
                                   (rect.height() - size.height()) // 2,
                                   size.width(), size.height(), pixmap)
                overlay = QColor(6, 14, 26)
                overlay.setAlphaF(max(0.78, backdrop._darkness))
                painter.fillRect(rect, overlay)
                return
        if backdrop._effects:
            backdrop._paint_glass_glow(painter, rect, backdrop._alpha)


class TextDialog(ThemedDialog):
    """通用详情对话框：键值表 + 可选长文本。"""

    def __init__(self, title: str, rows: Iterable[tuple[str, str]], long_text: str = "",
                 long_title: str = "详细内容", log_path: str = "", path_to_open: str = "",
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(820, 640)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 12, 22, 16)
        layout.setSpacing(10)
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        for index, (key, value) in enumerate(rows):
            key_label = QLabel(str(key))
            key_label.setObjectName("muted")
            value_label = QLabel(str(value))
            value_label.setWordWrap(True)
            value_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(key_label, index, 0, Qt.AlignTop)
            grid.addWidget(value_label, index, 1)
        layout.addLayout(grid)
        if long_text:
            layout.addWidget(SectionTitle(long_title))
            editor = QPlainTextEdit()
            editor.setReadOnly(True)
            editor.setPlainText(long_text)
            layout.addWidget(editor, 1)
        buttons = QDialogButtonBox()
        if path_to_open:
            open_button = buttons.addButton("打开所在目录", QDialogButtonBox.ActionRole)
            open_button.clicked.connect(lambda: reveal_folder(path_to_open))
        if log_path:
            log_button = buttons.addButton("打开日志文件", QDialogButtonBox.ActionRole)
            log_button.clicked.connect(lambda: open_path(log_path))
        copy_button = buttons.addButton("复制全部", QDialogButtonBox.ActionRole)
        copy_button.clicked.connect(lambda: copy_text("\n".join(f"{k}: {v}" for k, v in rows) + "\n\n" + long_text))
        close_button = buttons.addButton("关闭", QDialogButtonBox.AcceptRole)
        close_button.clicked.connect(self.accept)
        layout.addWidget(buttons)


class ConfirmDialog(QMessageBox):
    @classmethod
    def ask(cls, parent, title: str, text: str, detail: str = "") -> bool:
        box = QMessageBox(parent)
        box.setWindowTitle(title)
        box.setText(text)
        if detail:
            box.setInformativeText(detail)
        box.setIcon(QMessageBox.Question)
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        return box.exec() == QMessageBox.Yes


_VERSION_POPUP_OPACITY = 88


def set_version_popup_opacity(value: int) -> None:
    """设置版本卡片列表整体透明度（20~100），由主题应用后调用。"""
    global _VERSION_POPUP_OPACITY
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = 88
    _VERSION_POPUP_OPACITY = max(20, min(100, number))


def version_popup_opacity() -> int:
    return _VERSION_POPUP_OPACITY


class VersionCardPopup(QWidget):
    """自定义版本卡片弹出列表,统一应用深空玻璃主题。

    自动计算弹出位置:屏幕下方空间充足时向下弹,不足则向上弹。
    再次点击版本框、选中卡片或点击弹层外部都会关闭。
    """

    def __init__(self, combo: QComboBox, parent: QWidget | None = None):
        super().__init__(parent)
        self._combo = combo
        self.setWindowFlags(Qt.Popup | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setObjectName("versionCardPopup")
        
        # 主布局
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        
        # 卡片容器
        self._card_container = QFrame()
        self._card_container.setObjectName("versionCardContainer")
        self._card_layout = QVBoxLayout(self._card_container)
        self._card_layout.setContentsMargins(8, 8, 8, 8)
        self._card_layout.setSpacing(6)
        
        main_layout.addWidget(self._card_container)
        
        # 读取版本列表数据并生成卡片
        self._build_cards()
        
        # 应用深空玻璃样式
        from app.ui.theme import BASE
        c = BASE["glass"]
        a = max(0.20, min(1.0, version_popup_opacity() / 100.0))
        panel_a = round(0.30 + 0.66 * a, 3)
        card_a = round(0.16 + 0.50 * a, 3)
        hover_a = round(0.08 + 0.14 * a, 3)
        selected_a = round(0.14 + 0.20 * a, 3)
        self._card_container.setStyleSheet(f"""
            #versionCardContainer {{
                background: rgba(25, 38, 56, {panel_a});
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 12px;
            }}
            QFrame[versionCard="true"] {{
                background: rgba(35, 52, 75, {card_a});
                border: 1px solid rgba(255, 255, 255, 0.10);
                border-radius: 8px;
                padding: 10px 14px;
            }}
            QFrame[versionCard="true"]:hover {{
                background: rgba(85, 169, 255, {hover_a});
                border: 1px solid rgba(85, 169, 255, 0.35);
            }}
            QFrame#versionCardSelected {{
                background: rgba(85, 169, 255, {selected_a});
                border: 1px solid {c['accent']};
                border-radius: 8px;
                padding: 10px 14px;
            }}
            QFrame#versionCardSelected:hover {{
                background: rgba(85, 169, 255, {selected_a + 0.08:.3f});
                border: 1px solid {c['accent']};
            }}
            QLabel {{
                color: {c['text']};
                background: transparent;
                border: none;
            }}
            QLabel#versionLabel {{
                font-size: 10pt;
                font-weight: 600;
            }}
            QLabel#versionDetail {{
                font-size: 8.5pt;
                color: {c['muted']};
            }}
        """)
    
    def _build_cards(self) -> None:
        """根据 combo 数据生成版本卡片。"""
        count = self._combo.count()
        current_index = self._combo.currentIndex()
        
        for i in range(count):
            text = self._combo.itemText(i)
            data = self._combo.itemData(i)
            
            card = QFrame()
            card.setProperty("index", i)
            is_selected = (i == current_index)
            card.setObjectName("versionCardSelected" if is_selected else "")
            if not is_selected:
                card.setProperty("versionCard", True)
            card.setCursor(Qt.PointingHandCursor)
            
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(0, 0, 0, 0)
            card_layout.setSpacing(2)
            
            # 版本标签
            version_label = QLabel(text)
            version_label.setObjectName("versionLabel")
            card_layout.addWidget(version_label)
            
            # 版本详情(如果有data)
            if data:
                detail_label = QLabel(str(data))
                detail_label.setObjectName("versionDetail")
                card_layout.addWidget(detail_label)
            
            # 点击事件
            card.mousePressEvent = lambda event, idx=i: self._on_card_clicked(idx)
            
            self._card_layout.addWidget(card)
    
    def _on_card_clicked(self, index: int) -> None:
        """卡片点击:切换版本并关闭弹层。"""
        self._combo.setCurrentIndex(index)
        self.close()

    def combo(self) -> QComboBox:
        return self._combo

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        app = QGuiApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def hideEvent(self, event):  # noqa: N802
        app = QGuiApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        super().hideEvent(event)

    def closeEvent(self, event):  # noqa: N802
        if QComboBox._active_popup is self:
            QComboBox._active_popup = None
        super().closeEvent(event)

    def eventFilter(self, watched, event):  # noqa: N802
        """点击版本框本身时关闭弹层并吞掉这次点击，实现再次点击收起。"""
        if event.type() == QEvent.MouseButtonPress and self.isVisible():
            position = event.globalPosition().toPoint()
            if self._combo.rect().contains(self._combo.mapFromGlobal(position)):
                # 记录抑制窗口，防止系统把这次点击转发回下拉框后立即重新弹出
                self._combo._suppress_until = time.monotonic() + 0.30
                self.close()
                return True
            if not self.geometry().contains(position):
                self.close()
                return False
        elif event.type() == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            self.close()
            return True
        return super().eventFilter(watched, event)

    def show_near(self, combo: QComboBox) -> None:
        """在 combo 附近弹出,自动判断上方或下方。"""
        self.adjustSize()
        
        # 计算全局位置
        combo_global_pos = combo.mapToGlobal(combo.rect().bottomLeft())
        screen = QGuiApplication.screenAt(combo_global_pos)
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        
        screen_geometry = screen.availableGeometry()
        popup_height = self.sizeHint().height()
        
        # 判断下方空间是否充足
        space_below = screen_geometry.bottom() - combo_global_pos.y()
        space_above = combo_global_pos.y() - combo.height() - screen_geometry.top()
        
        if space_below >= popup_height or space_below >= space_above:
            # 向下弹出
            pos = combo.mapToGlobal(combo.rect().bottomLeft())
        else:
            # 向上弹出
            pos = combo.mapToGlobal(combo.rect().topLeft())
            pos.setY(pos.y() - popup_height)
        
        self.move(pos)
        self.show()
        self.raise_()
        self.activateWindow()

