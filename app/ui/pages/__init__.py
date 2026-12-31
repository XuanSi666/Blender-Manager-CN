"""页面基类。"""
from __future__ import annotations

from PySide6.QtWidgets import QWidget


class BasePage(QWidget):
    def __init__(self, ctx, window):
        super().__init__()
        self.ctx = ctx
        self.window = window

    def on_show(self) -> None:  # pragma: no cover - 子类覆盖
        pass

    def refresh(self) -> None:  # pragma: no cover - 子类覆盖
        pass
