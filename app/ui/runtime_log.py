"""只读查看本次和历史运行日志。"""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor, QTextDocument
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QPlainTextEdit,
                               QPushButton, QVBoxLayout)

from app.services import diagnostics
from app.ui.widgets import ThemedDialog, QComboBox, open_path


class RuntimeLogDialog(ThemedDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("管家运行日志")
        self.resize(920, 580)
        layout = QVBoxLayout(self)
        hint = QLabel("卡住后重启管家，请选“上次运行”，点击“定位卡顿”查看最近一次界面超时记录。"
                      "日志只保存在本机，分享前请检查插件名称和本地路径。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        row = QHBoxLayout()
        self.files = QComboBox()
        row.addWidget(self.files, 1)
        for text, action in (("刷新", self.reload), ("定位卡顿", self.locate_timeout), ("复制显示内容", self.copy),
                             ("打开目录", self.open_folder)):
            button = QPushButton(text)
            button.setObjectName("ghost")
            button.clicked.connect(action)
            row.addWidget(button)
        layout.addLayout(row)
        self.viewer = QPlainTextEdit()
        self.viewer.setReadOnly(True)
        layout.addWidget(self.viewer, 1)
        self.footer = QLabel()
        self.footer.setTextFormat(Qt.PlainText)
        self.footer.setWordWrap(True)
        self.footer.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.footer)
        self.files.currentIndexChanged.connect(self.reload)
        previous = False
        for path in diagnostics.sessions():
            label = ""
            if path == diagnostics.current():
                label = "本次运行  "
            elif not previous:
                label = "上次运行  "
                previous = True
            self.files.addItem(label + path.name, str(path))
        self.reload()

    def reload(self, *_):
        path = self.files.currentData()
        if not path:
            self.footer.setText(diagnostics.problem() or "暂无运行日志")
            return
        try:
            text = diagnostics.tail(Path(path))
        except OSError as exc:
            text = f"读取失败：{exc}"
        self.viewer.setPlainText(text)
        bar = self.viewer.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.footer.setText(diagnostics.problem() or path)

    def locate_timeout(self):
        self.reload()
        cursor = self.viewer.textCursor()
        cursor.movePosition(QTextCursor.End)
        match = self.viewer.document().find("Timeout (", cursor, QTextDocument.FindBackward)
        if match.isNull():
            self.footer.setText("显示范围内没有界面超时记录。可打开目录查看完整日志。")
            return
        self.viewer.setTextCursor(match)
        self.viewer.centerCursor()
        self.viewer.setFocus()
        self.footer.setText("已定位到最近一次界面超时，下方为当时的线程调用栈。")

    def copy(self):
        QApplication.clipboard().setText(self.viewer.toPlainText())
        self.footer.setText("已复制显示内容，分享前请检查个人信息。")

    def open_folder(self):
        if self.files.currentData():
            open_path(str(Path(self.files.currentData()).parent))


def show_log(parent):
    dialog = RuntimeLogDialog(parent)
    dialog.exec()
    dialog.deleteLater()
