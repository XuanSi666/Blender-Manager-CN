"""统一的深空玻璃消息提示弹窗。

系统自带的 QMessageBox 使用操作系统标题栏与默认配色，和深空玻璃主题不一致。
这里实现一个外观与版本卡片列表一致的提示框，并保持与 QMessageBox 常用接口兼容，
调用方只需改用本模块导出的 QMessageBox。
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel,
                               QMessageBox as QtMessageBox, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

from app.ui.theme import BASE

_Std = QtMessageBox.StandardButton
_Role = QtMessageBox.ButtonRole

_LABELS = {
    _Std.Ok: "确定",
    _Std.Save: "保存",
    _Std.Apply: "应用",
    _Std.Yes: "是",
    _Std.No: "否",
    _Std.Discard: "放弃",
    _Std.Cancel: "取消",
    _Std.Close: "关闭",
    _Std.Reset: "重置",
}

_ORDER = [_Std.Yes, _Std.No, _Std.Ok, _Std.Save, _Std.Apply,
          _Std.Discard, _Std.Cancel, _Std.Close, _Std.Reset]

_ICON_COLORS = {
    QtMessageBox.Icon.Information: "#55a9ff",
    QtMessageBox.Icon.Question: "#55a9ff",
    QtMessageBox.Icon.Warning: "#f2c14e",
    QtMessageBox.Icon.Critical: "#ff6b6b",
}


class GlassMessageBox(QDialog):
    """深空玻璃卡片风格的消息提示框（接口兼容 QMessageBox 常用部分）。

    注意：类名不能叫 QMessageBox。PySide6 会把 Python 类名当作 Qt 元对象类名，
    与原生 QMessageBox 同名后，Windows 平台插件在显示窗口时会把它当作真正的
    QMessageBox 处理，触发访问冲突（0xC0000005）直接结束进程。
    """

    Icon = QtMessageBox.Icon
    StandardButton = QtMessageBox.StandardButton
    ButtonRole = QtMessageBox.ButtonRole
    NoButton = _Std.NoButton
    Ok = _Std.Ok
    Save = _Std.Save
    Apply = _Std.Apply
    Yes = _Std.Yes
    No = _Std.No
    Discard = _Std.Discard
    Cancel = _Std.Cancel
    Close = _Std.Close
    Reset = _Std.Reset
    Question = QtMessageBox.Icon.Question
    Information = QtMessageBox.Icon.Information
    Warning = QtMessageBox.Icon.Warning
    Critical = QtMessageBox.Icon.Critical
    ActionRole = _Role.ActionRole
    DestructiveRole = _Role.DestructiveRole
    RejectRole = _Role.RejectRole
    AcceptRole = _Role.AcceptRole

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._anchor = parent if isinstance(parent, QWidget) else None
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowModality(Qt.WindowModal)
        self._selected: _Std | None = None
        self._clicked: QPushButton | None = None
        self._buttons: dict[_Std, QPushButton] = {}
        self._custom_buttons: list[QPushButton] = []
        self._drag_offset: QPoint | None = None
        self._icon = QtMessageBox.Icon.Information
        self._build()

    # ---------- 构建 ----------
    def set_brand_icon(self, icon):
        self.setWindowIcon(icon)
        self._brand.setPixmap(icon.pixmap(self._brand.size(), self.devicePixelRatioF()))

    def _build(self) -> None:
        c = BASE["glass"]
        outermost = QVBoxLayout(self)
        outermost.setContentsMargins(0, 0, 0, 0)
        self._card = QFrame()
        self._card.setObjectName("glassMessage")
        outermost.addWidget(self._card)

        card = QVBoxLayout(self._card)
        card.setContentsMargins(18, 15, 18, 14)
        card.setSpacing(10)

        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        self._brand = QLabel()
        self._brand.setFixedSize(24, 24)
        self.set_brand_icon(self.windowIcon())
        title_row.addWidget(self._brand)
        self._dot = QLabel()
        self._dot.setFixedSize(9, 9)
        self._title_label = QLabel("提示")
        self._title_label.setObjectName("gmTitle")
        close_button = QPushButton("×")
        close_button.setObjectName("gmClose")
        close_button.setFixedSize(22, 22)
        close_button.setCursor(Qt.PointingHandCursor)
        close_button.clicked.connect(self.reject)
        title_row.addWidget(self._title_label)
        title_row.addStretch()
        title_row.addWidget(self._dot, 0, Qt.AlignVCenter)
        title_row.addWidget(close_button, 0, Qt.AlignTop)
        card.addLayout(title_row)

        self._scroll = QScrollArea()
        self._scroll.setObjectName("gmScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        body.setObjectName("gmBody")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(8)
        self._text = QLabel("")
        self._text.setObjectName("gmText")
        self._text.setWordWrap(True)
        self._detail = QLabel("")
        self._detail.setObjectName("gmDetail")
        self._detail.setWordWrap(True)
        self._detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._detail.setVisible(False)
        body_layout.addWidget(self._text)
        body_layout.addWidget(self._detail)
        body_layout.addStretch()
        self._scroll.setWidget(body)
        card.addWidget(self._scroll)

        self._button_row = QHBoxLayout()
        self._button_row.setSpacing(8)
        self._button_row.addStretch()
        card.addLayout(self._button_row)

        self.setStyleSheet(f"""
            QFrame#glassMessage {{
                background: #162232;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 12px;
            }}
            QWidget#gmBody {{ background: transparent; }}
            QScrollArea#gmScroll {{ background: transparent; border: none; }}
            QLabel#gmTitle {{ color:{c['title']}; font-size:11pt; font-weight:600; background:transparent; }}
            QLabel#gmText {{ color:{c['text']}; font-size:9.5pt; background:transparent; }}
            QLabel#gmDetail {{ color:{c['muted']}; font-size:8.5pt; background:transparent; }}
            QPushButton#gmClose {{ background:transparent; border:none; color:{c['muted']};
                                   font-size:12pt; padding:0; }}
            QPushButton#gmClose:hover {{ color:{c['text']}; }}
            QPushButton#gmPrimary {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #3c8bda, stop:1 #2a6dbb);
                border: 1px solid rgba(140, 200, 255, 0.45);
                border-radius: 8px; padding: 6px 16px; color: #f4faff; font-weight: 600;
            }}
            QPushButton#gmPrimary:hover {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #4a9ae8, stop:1 #3078c6);
            }}
            QPushButton#gmGhost {{
                background: rgba(255, 255, 255, 0.05);
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 8px; padding: 6px 16px; color: {c['text']};
            }}
            QPushButton#gmGhost:hover {{
                background: rgba(85, 169, 255, 0.18);
                border-color: rgba(85, 169, 255, 0.45);
            }}
            QPushButton#gmDanger {{
                background: rgba(255, 107, 107, 0.16);
                border: 1px solid rgba(255, 107, 107, 0.45);
                border-radius: 8px; padding: 6px 16px; color: #ffd7d7;
            }}
            QPushButton#gmDanger:hover {{ background: rgba(255, 107, 107, 0.28); }}
        """)
        self.set_icon(self._icon)
        self._fit()

    def _fit(self) -> None:
        """按正文长度与按钮宽度估算窗口宽度，并限制滚动区高度。"""
        self.setMinimumWidth(390)
        self.setMaximumWidth(680)
        hint = self._text.sizeHint()
        metrics = self._text.fontMetrics()
        texts = [self._buttons[std].text() for std in _ORDER if std in self._buttons]
        texts += [widget.text() for widget in self._custom_buttons]
        # 每个按钮约 32px 内边距 + 边框，再留 8px 间距与两侧边距
        buttons_width = sum(metrics.horizontalAdvance(text) + 46 for text in texts)
        buttons_width += 8 * max(0, len(texts) - 1) + 40
        width = max(390, min(680, max(hint.width() + 60, buttons_width)))
        self.setFixedWidth(width)
        self._text.setFixedWidth(width - 40)
        self._text.adjustSize()
        height = self._text.sizeHint().height()
        if self._detail.isVisible():
            self._detail.setFixedWidth(width - 40)
            self._detail.adjustSize()
            height += self._detail.sizeHint().height()
        self._scroll.setFixedHeight(max(46, min(300, height)))

    # ---------- 兼容 QMessageBox 接口 ----------
    def showEvent(self, event) -> None:  # noqa: N802
        # 标题栏文字在显示时从 windowTitle 同步，避免重写 setWindowTitle
        # （在已有窗口可见时重写该方法会触发 Qt6Widgets 访问冲突）。
        title = self.windowTitle()
        label = getattr(self, "_title_label", None)
        if title and label is not None:
            label.setText(title)
        super().showEvent(event)

    def setText(self, text: str) -> None:  # noqa: N802
        self._text.setText(str(text))
        self._fit()

    def text(self) -> str:
        return self._text.text()

    def setInformativeText(self, text: str) -> None:  # noqa: N802
        self._detail.setText(str(text))
        self._detail.setVisible(bool(text))
        self._fit()

    def setDetailedText(self, text: str) -> None:  # noqa: N802
        self._detail.setText(str(text))
        self._detail.setVisible(bool(text))
        self._fit()

    def setIcon(self, icon) -> None:  # noqa: N802
        self.set_icon(icon)

    def set_icon(self, icon) -> None:
        self._icon = icon
        dot = getattr(self, "_dot", None)
        if dot is not None:
            color = _ICON_COLORS.get(icon, "#55a9ff")
            dot.setStyleSheet(f"background:{color}; border-radius:4px;")

    def setStandardButtons(self, buttons) -> None:  # noqa: N802
        for std, widget in list(self._buttons.items()):
            self._button_row.removeWidget(widget)
            widget.deleteLater()
        self._buttons.clear()
        value = int(buttons)
        for std in _ORDER:
            if value & int(std):
                self._add_standard(std)
        self._fit()

    def setDefaultButton(self, button) -> None:  # noqa: N802
        widget = button if isinstance(button, QPushButton) else self.button(button)
        if widget is not None:
            widget.setDefault(True)
            widget.setFocus()

    def button(self, which) -> QPushButton:  # noqa: N802
        std = _Std(which) if not isinstance(which, _Std) else which
        if std not in self._buttons:
            self._add_standard(std)
        return self._buttons[std]

    def addButton(self, text: str, role) -> QPushButton:  # noqa: N802
        if role == _Role.DestructiveRole:
            style = "gmDanger"
        elif role in (_Role.RejectRole, _Role.NoRole):
            style = "gmGhost"
        else:
            style = "gmPrimary"
        widget = QPushButton(str(text))
        widget.setObjectName(style)
        widget.setCursor(Qt.PointingHandCursor)
        widget.clicked.connect(lambda: self._finish_custom(widget))
        self._button_row.addWidget(widget)
        self._custom_buttons.append(widget)
        self._fit()
        return widget

    def clickedButton(self) -> QPushButton | None:  # noqa: N802
        return self._clicked

    def _add_standard(self, std: _Std) -> None:
        widget = QPushButton(_LABELS.get(std, str(int(std))))
        widget.setObjectName("gmPrimary" if std in (_Std.Ok, _Std.Yes, _Std.Save, _Std.Apply)
                              else "gmGhost")
        widget.setCursor(Qt.PointingHandCursor)
        widget.clicked.connect(lambda: self._finish(std))
        self._button_row.addWidget(widget)
        self._buttons[std] = widget

    # ---------- 运行 ----------
    def _finish(self, std: _Std) -> None:
        self._selected = std
        self._clicked = self._buttons.get(std)
        self.accept()

    def _finish_custom(self, widget: QPushButton) -> None:
        self._selected = None
        self._clicked = widget
        self.accept()

    def exec(self) -> int:  # noqa: N802
        self._fit()
        self.adjustSize()
        anchor = getattr(self, "_anchor", None)
        if anchor is not None:
            # 页面的 BasePage 把 window 存成了主窗口实例（不是方法），需要兼容两种形式
            window = getattr(anchor, "window", None)
            host = window() if callable(window) else window
            if not isinstance(host, QWidget):
                host = anchor
            center = host.frameGeometry().center()
            self.move(center.x() - self.width() // 2, center.y() - self.height() // 2)
        super().exec()
        return int(self._selected) if self._selected is not None else int(_Std.NoButton)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape:
            if _Std.Cancel in self._buttons:
                self._finish(_Std.Cancel)
            elif _Std.No in self._buttons:
                self._finish(_Std.No)
            else:
                self.reject()
            return
        super().keyPressEvent(event)

    # 允许拖动标题区域移动弹窗
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and event.position().y() <= 46:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    # ---------- 静态便捷方法 ----------
    @classmethod
    def _show(cls, parent, title: str, text: str, icon, buttons, default) -> int:
        box = cls(parent)
        box.setWindowTitle(title)
        box.setIcon(icon)
        box.setText(text)
        box.setStandardButtons(buttons)
        if default is not None:
            box.setDefaultButton(default)
        return box.exec()

    @classmethod
    def information(cls, parent, title: str, text: str,
                    buttons=_Std.Ok, defaultButton=_Std.Ok) -> int:  # noqa: N802
        return cls._show(parent, title, text, QtMessageBox.Icon.Information, buttons, defaultButton)

    @classmethod
    def warning(cls, parent, title: str, text: str,
                buttons=_Std.Ok, defaultButton=_Std.Ok) -> int:  # noqa: N802
        return cls._show(parent, title, text, QtMessageBox.Icon.Warning, buttons, defaultButton)

    @classmethod
    def critical(cls, parent, title: str, text: str,
                 buttons=_Std.Ok, defaultButton=_Std.Ok) -> int:  # noqa: N802
        return cls._show(parent, title, text, QtMessageBox.Icon.Critical, buttons, defaultButton)

    @classmethod
    def question(cls, parent, title: str, text: str,
                 buttons=_Std.Yes | _Std.No, defaultButton=_Std.No) -> int:  # noqa: N802
        return cls._show(parent, title, text, QtMessageBox.Icon.Question, buttons, defaultButton)


# 调用方统一使用 QMessageBox 这个名字；实际实现是独立类名的 GlassMessageBox
QMessageBox = GlassMessageBox
