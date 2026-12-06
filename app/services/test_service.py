"""批量兼容性测试调度：限制并发、汇总进度、结果落盘。"""
from __future__ import annotations

import threading
import traceback
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from app.core import tester
from app.models import AddonInfo, BlenderVersion, STATUS_ERROR, STATUS_FAILED, STATUS_SUCCESS
from app.services.database import Store


class _TaskSignals(QObject):
    progress = Signal(int, int, str)
    result = Signal(object)
    finished = Signal(dict)


class _TestRunnable(QRunnable):
    def __init__(self, service: "BatchTestService", version: BlenderVersion, addon: AddonInfo):
        super().__init__()
        self.service = service
        self.version = version
        self.addon = addon

    def run(self) -> None:
        self.service._run_one(self.version, self.addon)


class BatchTestService(QObject):
    """一次批量测试的调度器。每个实例独立线程池，互不影响。"""

    progress = Signal(int, int, str)      # 已完成, 总数, 当前插件
    resultReady = Signal(object)          # TestResult
    batchFinished = Signal(dict)          # 统计信息
    log = Signal(str)

    def __init__(self, store: Store, parent: QObject | None = None):
        super().__init__(parent)
        self.store = store
        self._pool: QThreadPool | None = None
        self._signals = _TaskSignals()
        self._signals.progress.connect(self.progress)
        self._signals.result.connect(self._handle_result)
        self._signals.finished.connect(self._handle_finished)
        self._lock = threading.Lock()
        self._total = 0
        self._done = 0
        self._counts = {"success": 0, "failed": 0, "error": 0}
        self._cancelled = False
        self._log_dir = ""
        self._timeout = 120
        self._running = False

    @property
    def running(self) -> bool:
        return self._running

    def start(self, tasks: list[tuple[BlenderVersion, AddonInfo]], timeout: float,
              log_dir: str, concurrency: int = 2, trigger: str = "manual") -> bool:
        if self._running or not tasks:
            return False
        self._running = True
        self._cancelled = False
        self._timeout = timeout
        self._log_dir = log_dir
        self._total = len(tasks)
        self._done = 0
        self._counts = {"success": 0, "failed": 0, "error": 0}
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(max(1, min(int(concurrency or 1), 8)))
        for version, addon in tasks:
            runnable = _TestRunnable(self, version, addon)
            self._pool.start(runnable)
        return True

    def cancel(self) -> None:
        if not self._running:
            return
        self._cancelled = True
        self._running = False
        if self._pool:
            self._pool.clear()
            self._pool.waitForDone(500)
        with self._lock:
            self._done = self._total
        # 必须发出完成信号，否则界面会一直停在“正在处理中”
        self._signals.finished.emit(self._summary())

    def _run_one(self, version: BlenderVersion, addon: AddonInfo) -> None:
        if self._cancelled:
            with self._lock:
                self._done += 1
                remaining = self._total - self._done
            if remaining <= 0:
                self._signals.finished.emit(self._summary())
            return
        try:
            result = tester.run_addon_test(version, addon, self._timeout, self._log_dir, trigger="batch")
        except Exception as exc:
            from app.models import new_id, TestResult
            result = TestResult(
                id=new_id(), module=addon.module, addon_name=addon.name, addon_version=addon.version,
                kind=addon.kind, blender_version=version.version, exe=version.exe,
                addon_path=addon.path, fingerprint=addon.fingerprint, status=STATUS_ERROR,
                message=f"测试调度异常：{exc}", tested_at=__import__("time").time(),
                trigger="batch",
            )
        try:
            with self._lock:
                self.store.add_test(result)
                if result.status == STATUS_SUCCESS:
                    self._counts["success"] += 1
                elif result.status == STATUS_FAILED:
                    self._counts["failed"] += 1
                else:
                    self._counts["error"] += 1
                self._done += 1
                done = self._done
        except Exception:
            self.log.emit(traceback.format_exc())
            with self._lock:
                self._done += 1
                done = self._done
        self._signals.result.emit(result)
        self._signals.progress.emit(done, self._total, addon.name)
        if done >= self._total:
            self._signals.finished.emit(self._summary())

    def _handle_result(self, result: Any) -> None:
        self.resultReady.emit(result)

    def _summary(self) -> dict[str, Any]:
        return {
            "total": self._total, "done": self._done,
            "counts": dict(self._counts), "cancelled": self._cancelled,
        }

    def _handle_finished(self, summary: dict[str, Any]) -> None:
        self._running = False
        self.batchFinished.emit(summary)
