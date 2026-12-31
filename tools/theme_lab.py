"""2.0 主题独立预览窗口（仅用于开发 / 验收，不参与主程序）。

用法：
    python tools/theme_lab.py                 # 打开预览窗口
    python tools/theme_lab.py --shot out.png  # 离屏截图后退出

所有参数默认取自 app.config.DEFAULT_SETTINGS，可通过命令行覆盖，
用于确认原有透明度和圆角参数仍然生效。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QProgressBar,
    QPushButton, QRadioButton, QSlider, QSpinBox, QTabWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.config import DEFAULT_SETTINGS
from app.ui.theme import stylesheet


class ThemeLab(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Blender 管家 1.0 · 主题控件预览")
        self.resize(880, 620)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.setSpacing(14)

        title = QLabel("深空玻璃 · 控件一致性预览")
        title.setObjectName("pageTitle")
        layout.addWidget(title)

        row = QHBoxLayout()
        row.setSpacing(10)
        for text, name in (("主按钮", ""), ("次按钮", "ghost"), ("危险操作", "danger")):
            button = QPushButton(text)
            if name:
                button.setObjectName(name)
            row.addWidget(button)
        disabled = QPushButton("禁用按钮")
        disabled.setEnabled(False)
        row.addWidget(disabled)
        row.addStretch(1)
        layout.addLayout(row)

        form = QGridLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        form.addWidget(QLabel("输入框"), 0, 0)
        edit = QLineEdit("C:\\Program Files\\Blender Foundation")
        form.addWidget(edit, 0, 1, 1, 2)
        form.addWidget(QLabel("下拉框"), 1, 0)
        combo = QComboBox()
        combo.addItems(["自动判断", "5.2.4 LTS", "4.5.3 LTS", "3.6 LTS"])
        form.addWidget(combo, 1, 1)
        spin = QSpinBox()
        spin.setRange(0, 100)
        spin.setValue(72)
        form.addWidget(spin, 1, 2)
        form.addWidget(QLabel("复选框"), 2, 0)
        checks = QHBoxLayout()
        check_on = QCheckBox("启用玻璃高光")
        check_on.setChecked(True)
        check_off = QCheckBox("未选中")
        check_off.setEnabled(False)
        checks.addWidget(check_on)
        checks.addWidget(check_off)
        radio = QRadioButton("单选")
        radio.setChecked(True)
        checks.addWidget(radio)
        checks.addStretch(1)
        form.addLayout(checks, 2, 1, 1, 2)
        layout.addLayout(form)

        table = QTableWidget(3, 3)
        table.setHorizontalHeaderLabels(["版本", "插件数", "状态"])
        for row_index, values in enumerate((("5.2.4", "18", "就绪"),
                                            ("4.5.3", "12", "就绪"),
                                            ("3.6", "7", "未启动"))):
            for col, value in enumerate(values):
                table.setItem(row_index, col, QTableWidgetItem(value))
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setStretchLastSection(True)
        table.setMinimumHeight(150)
        layout.addWidget(table)

        tabs = QTabWidget()
        page_one = QWidget()
        one_layout = QVBoxLayout(page_one)
        one_layout.addWidget(QLabel("标签页内容：下拉框展开列表、表格选中行与输入框焦点应保持一致。"))
        list_widget = QListWidget()
        list_widget.addItems(["插件目录 A", "插件目录 B", "插件目录 C"])
        one_layout.addWidget(list_widget)
        tabs.addTab(page_one, "常规")
        tabs.addTab(QWidget(), "高级")
        layout.addWidget(tabs, 1)

        bottom = QHBoxLayout()
        menu_button = QPushButton("打开菜单")
        menu = QMenu(menu_button)
        menu.addAction("检测新版本")
        menu.addAction("打开插件目录")
        menu.addSeparator()
        menu.addAction("禁用项").setEnabled(False)
        menu_button.setMenu(menu)
        bottom.addWidget(menu_button)
        progress = QProgressBar()
        progress.setValue(62)
        bottom.addWidget(progress, 1)
        slider = QSlider(Qt.Horizontal)
        slider.setValue(60)
        bottom.addWidget(slider)
        layout.addLayout(bottom)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--shot", default="")
    parser.add_argument("--opacity", type=int, default=DEFAULT_SETTINGS["glass_opacity"])
    parser.add_argument("--card-opacity", type=int, default=DEFAULT_SETTINGS["card_opacity"])
    parser.add_argument("--popup-opacity", type=int, default=DEFAULT_SETTINGS["version_popup_opacity"])
    parser.add_argument("--card-radius", type=int, default=DEFAULT_SETTINGS["card_radius"])
    parser.add_argument("--input-radius", type=int, default=DEFAULT_SETTINGS["input_radius"])
    parser.add_argument("--dropdown-radius", type=int, default=DEFAULT_SETTINGS["dropdown_radius"])
    parser.add_argument("--border-opacity", type=int, default=DEFAULT_SETTINGS["border_opacity"])
    parser.add_argument("--edge-highlight", type=int, default=DEFAULT_SETTINGS["edge_highlight"])
    args = parser.parse_args()
    if args.shot:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(stylesheet(
        "glass", args.opacity, bool(DEFAULT_SETTINGS["liquid_glass"]),
        DEFAULT_SETTINGS["custom_bg"] or None, DEFAULT_SETTINGS["custom_border"] or None,
        args.card_opacity, args.edge_highlight, args.card_radius,
        args.input_radius, args.dropdown_radius, args.border_opacity,
        args.popup_opacity, DEFAULT_SETTINGS["version_chip_radius"]))
    window = ThemeLab()
    window.show()
    if args.shot:
        app.processEvents()
        window.grab().save(args.shot)
        return 0
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())