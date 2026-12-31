"""限制同时运行的 Blender 数量，在 Qt 主线程统一接收结果、保存并更新进度。"""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Signal

from app.core import tester
from app.models import AddonInfo, BlenderVersion, STATUS_ERROR, STATUS_FAILED, STATUS_SUCCESS
from app.services.database import Store
from app.services import diagnostics as diag


class BatchTestService(QObject):
    progress = Signal(int, int, str)
    resultReady = Signal(object)
    batchFinished = Signal(dict)
    log = Signal(str)

    def __init__(self, store: Store, parent: QObject | None = None):
        super().__init__(parent)
        self.store = store
        self._running = False
        self._timer = QTimer(self)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self._poll)

    @property
    def running(self) -> bool:
        return self._running

    def start(self, tasks: list[tuple[BlenderVersion, AddonInfo]], timeout: float,
              log_dir: str, concurrency: int = 2, trigger: str = "batch") -> bool:
        if self._running or not tasks:
            return False
        self._limit = max(1, min(int(concurrency or 1), 8))
        self._pool = ThreadPoolExecutor(max_workers=self._limit, thread_name_prefix="BlenderTest")
        self._cancel = Event()
        self._waiting = deque(tasks)
        self._active = {}
        self._timeout = timeout
        self._log_dir = log_dir
        self._trigger = trigger
        self._total = len(tasks)
        self._done = 0
        self._counts = {STATUS_SUCCESS: 0, STATUS_FAILED: 0, STATUS_ERROR: 0}
        self._unsaved = 0
        self._warnings = 0
        self._error = ""
        self._started = monotonic()
        self._last_progress = None
        self._last_note = -10
        diag.log("检测批次开始", 总数=self._total, 并发=self._limit, 单项超时秒=timeout)
        self._running = True
        self._schedule()
        self._timer.start()
        self._report()
        return True

    def _schedule(self):
        while self._waiting and len(self._active) < self._limit:
            version, addon = self._waiting.popleft()
            diag.log("提交检测", 序号=self._total - len(self._waiting), 版本=version.version, 模块=addon.module)
            try:
                finishing = Event()
                future = self._pool.submit(
                    tester.run_addon_test, version, addon, self._timeout, self._log_dir,
                    trigger=self._trigger, cancel_event=self._cancel, finishing=finishing)
            except Exception as exc:
                diag.error("提交检测失败")
                self._error = f"启动检测失败：{exc}"
                self._waiting.clear()
                break
            self._active[future] = (version, addon, finishing)

    def _report(self):
        if self._active:
            versions = "、".join(dict.fromkeys(v.version for v, _, _ in self._active.values()))
            names = list(dict.fromkeys(a.name for _, a, _ in self._active.values()))
            subject = names[0] if len(names) == 1 else f"{names[0]} 等 {len(names)} 个插件"
            finishing = sum(event.is_set() for _, _, event in self._active.values())
            note = f" · {finishing} 项正在收尾" if finishing else ""
            label = f"已用 {int(monotonic() - self._started)} 秒{note} · Blender {versions} · {subject}"
        else:
            label = "已取消" if self._cancel.is_set() else "检测结束"
        progress = (self._done, self._total, label)
        elapsed = int(monotonic() - self._started)
        if elapsed - self._last_note >= 10 or not self._last_progress or self._done != self._last_progress[0]:
            self._last_note = elapsed
            diag.log("检测进度", 完成=f"{self._done}/{self._total}", 运行=len(self._active),
                     排队=len(self._waiting), 状态=label)
        if progress != self._last_progress:
            self._last_progress = progress
            self.progress.emit(*progress)

    def _poll(self):
        if not self._running:
            return
        # 每次只处理已经返回的任务。工作线程不调用 Qt，也不写共享的数据库。
        results = []
        for future in list(self._active):
            if not future.done():
                continue
            version, addon, _ = self._active.pop(future)
            try:
                result = future.result()
            except Exception as exc:
                diag.error("检测线程异常")
                result = tester._base_result(version, addon, self._trigger)
                result.message = f"检测异常：{exc}"
            diag.log("主线程收到结果", 版本=version.version, 模块=addon.module, 结果=result.status,
                     耗时毫秒=result.duration_ms, 超时=result.timed_out)
            self._warnings += int(bool(result.cleanup_warning))
            results.append(result)
        if results:
            try:
                diag.log("保存记录开始", 数量=len(results))
                self.store.add_tests(results)
                diag.log("保存记录完成", 数量=len(results))
            except Exception as exc:
                diag.error("保存检测记录失败")
                self._unsaved += len(results)
                self._error = f"记录保存失败：{exc}"
                self.log.emit(self._error)
            for result in results:
                self._done += 1
                self._counts[result.status if result.status in self._counts else STATUS_ERROR] += 1
                self.resultReady.emit(result)
        self._schedule()
        self._report()
        if not self._active and not self._waiting:
            self._finish()

    def cancel(self) -> None:
        if not self._running:
            return
        self._timer.stop()
        diag.log("停止检测调度", 运行=len(self._active), 排队=len(self._waiting))
        self._waiting.clear()
        # 先收下已经完成的结果，再通知仍在运行的子进程停止。
        self._poll()
        if self._running:
            self._cancel.set()
            self._active.clear()
            self._finish()

    def _finish(self):
        self._timer.stop()
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._running = False
        diag.log("检测批次结束", 完成=f"{self._done}/{self._total}", 统计=self._counts,
                 收尾警告=self._warnings, 未保存=self._unsaved, 取消=self._cancel.is_set(), 耗时秒=round(monotonic() - self._started, 3))
        self.batchFinished.emit({
            "total": self._total, "done": self._done, "counts": dict(self._counts),
            "cancelled": self._cancel.is_set() or self._done < self._total,
            "cleanup_warnings": self._warnings, "unsaved": self._unsaved, "error": self._error,
        })
