"""后台任务线程封装，避免界面阻塞。"""
from __future__ import annotations

import traceback
from typing import Any, Callable

from PySide6.QtCore import QThread, Signal

from app.services import diagnostics


class FunctionWorker(QThread):
    """在子线程执行一个函数，结果通过信号回到界面线程。"""

    done = Signal(object)
    failed = Signal(str, str)   # message, traceback
    progress = Signal(str)

    def __init__(self, func: Callable[..., Any], *args: Any, **kwargs: Any):
        super().__init__()
        self._func = func
        self._args = args
        self._kwargs = kwargs

    def run(self) -> None:
        try:
            result = self._func(*self._args, **self._kwargs)
        except Exception as exc:  # pragma: no cover - 显示给用户
            trace = traceback.format_exc()
            diagnostics.error("后台任务失败", trace)
            self.failed.emit(str(exc), trace)
            return
        self.done.emit(result)


class ProgressWorker(QThread):
    """带进度回调的子线程：func(progress_cb) -> result。

    progress_cb(done, total, label) 会被转换成信号，界面线程安全更新。
    """

    progress = Signal(int, int, str)
    done = Signal(object)
    failed = Signal(str, str)

    def __init__(self, func: Callable[[Callable[[int, int, str], None]], Any]):
        super().__init__()
        self._func = func

    def _report(self, done: int, total: int, label: str) -> None:
        self.progress.emit(int(done), int(total), str(label))

    def run(self) -> None:
        try:
            result = self._func(self._report)
        except Exception as exc:
            trace = traceback.format_exc()
            diagnostics.error("后台任务失败", trace)
            self.failed.emit(str(exc), trace)
            return
        self.done.emit(result)
