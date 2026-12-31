"""跟踪“由管家启动”的 Blender 会话，在退出时按需自动保存偏好与插件状态。

用户要求：
- 自动保存只在 Blender 由管家启动时生效；从桌面直接打开 Blender 不触发；
- Blender 运行期间不保存，退出后再读取；
- 只有相关设置确实发生变化时才创建快照。
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from app.core import prefs_backup, prefs_state
from app.models import BlenderVersion
from app.workers.tasks import FunctionWorker


class SessionWatcher(QObject):
    statusMessage = Signal(str)
    snapshotSaved = Signal(object)   # {"record": dict, "retention": dict, "message": str}

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self._sessions: list[dict] = []
        self._workers: list[FunctionWorker] = []
        self._timer = QTimer(self)
        self._timer.setInterval(3000)
        self._timer.timeout.connect(self._poll)

    def _settings(self) -> tuple[bool, int]:
        settings = self.ctx.store.settings
        enabled = bool(settings.get("prefs_autosave", True))
        try:
            keep = int(settings.get("prefs_keep_count", prefs_backup.DEFAULT_KEEP) or 0)
        except (TypeError, ValueError):
            keep = prefs_backup.DEFAULT_KEEP
        return enabled, max(1, min(100, keep))

    def launch(self, version: BlenderVersion, file_path: str | None = None) -> subprocess.Popen:
        """启动 Blender；启用自动保存时记录基线并开始跟踪会话。

        file_path 为空时打开空白场景；传入 .blend 时直接用该版本打开工程，
        与右下角“启动 Blender”使用同一套会话跟踪，退出后同样会自动保存快照。
        """
        args = [version.exe]
        if file_path:
            args.append(str(file_path))
        proc = subprocess.Popen(args, cwd=str(Path(version.exe).parent))
        # 记录启动次数与最近使用时间：版本卡片栏按此排序，首页默认选中最近使用的版本
        try:
            self.ctx.record_version_use(version.exe)
        except Exception:
            pass
        enabled, _keep = self._settings()
        if enabled:
            try:
                baseline = prefs_backup.signature(version, self.ctx.extra_dirs())
            except Exception:
                baseline = ""
            self._sessions.append({
                "proc": proc,
                "version": version,
                "baseline": baseline,
                "started": time.time(),
            })
            if not self._timer.isActive():
                self._timer.start()
        return proc

    def _poll(self) -> None:
        if not self._sessions:
            self._timer.stop()
            return
        for session in list(self._sessions):
            try:
                code = session["proc"].poll()
            except Exception:
                code = 0
            if code is None:
                continue
            self._sessions.remove(session)
            self._finish_session(session)
        if not self._sessions:
            self._timer.stop()

    def _finish_session(self, session: dict) -> None:
        enabled, keep = self._settings()
        version: BlenderVersion = session["version"]
        if not enabled:
            self.statusMessage.emit(
                f"自动保存已关闭，跳过 Blender {version.version} 的偏好设置快照。")
            return
        self.statusMessage.emit(
            f"Blender {version.version} 已退出，正在检查偏好设置是否有变化…")
        worker = FunctionWorker(self._finish_job, version, session.get("baseline", ""), keep,
                                list(self.ctx.extra_dirs()))
        worker.done.connect(self._finish_done)
        worker.failed.connect(self._finish_failed)
        worker.finished.connect(lambda w=worker: self._forget(w))
        self._workers.append(worker)
        worker.start()

    def _forget(self, worker: FunctionWorker) -> None:
        try:
            self._workers.remove(worker)
        except ValueError:
            pass

    def check_now(self) -> None:
        """立即检查一次会话状态；用于退出前避免等待 3 秒轮询。"""
        if self._sessions:
            self._poll()

    def busy(self) -> bool:
        """是否还有快照任务在保存（用于退出前等待，通常一两秒完成）。"""
        return any(worker.isRunning() or not worker.isFinished()
                   for worker in list(self._workers))

    def wait_idle(self, timeout_ms: int = 12000) -> bool:
        deadline = time.time() + max(0, int(timeout_ms)) / 1000.0
        while time.time() < deadline:
            if not self.busy():
                return True
            for worker in list(self._workers):
                remaining = int(max(0.05, deadline - time.time()) * 1000)
                worker.wait(min(200, remaining))
        return not self.busy()

    def _finish_job(self, version: BlenderVersion, baseline: str, keep: int,
                    extra_dirs: list[str]) -> dict:
        started = time.time()
        prefs = prefs_state.prefs_file(version)
        if prefs is None:
            return {"saved": False,
                    "message": f"Blender {version.version} 没有生成 userpref.blend，未创建设置快照。"}
        current = prefs_backup.signature(version, extra_dirs)
        if baseline and current == baseline:
            return {"saved": False,
                    "message": f"Blender {version.version} 本次没有修改偏好设置，未创建设置快照。"}
        record = prefs_backup.create_snapshot(
            self.ctx.store, version, reason="自动保存（管家启动 Blender）", extra_dirs=extra_dirs)
        retention = prefs_backup.apply_retention(self.ctx.store, keep)
        elapsed = time.time() - started
        enabled_text = (record.get("enabled_count", 0)
                        if record.get("enabled_known", True) else "未知")
        message = (f"已自动保存 Blender {version.version} 的偏好与插件状态的设置快照"
                   f"（安装 {record.get('installed_count', 0)} 个 · 启用 {enabled_text} 个，"
                   f"用时 {elapsed:.1f} 秒）")
        if retention.get("deleted"):
            message += f"；清理旧设置快照 {retention['deleted']} 份"
        if retention.get("permanent"):
            message += "；30 天无变化的最新设置快照已设为永久"
        risk_count = int(record.get("risk_count", 0) or 0)
        if risk_count:
            message += f"；注意 {risk_count} 个第三方插件位于安装目录内，需要另行备份插件文件"
        online_count = int(record.get("online_count", 0) or 0)
        if online_count:
            message += f"；{online_count} 个官方在线扩展无需备份，恢复后可在 Blender 获取扩展中重装"
        return {"saved": True, "record": record, "retention": retention, "message": message}

    def _finish_done(self, result: dict) -> None:
        message = str((result or {}).get("message", ""))
        if message:
            self.statusMessage.emit(message)
        if (result or {}).get("saved"):
            self.snapshotSaved.emit(result)

    def _finish_failed(self, message: str, trace: str) -> None:
        self.statusMessage.emit(f"自动保存偏好设置快照失败：{message}")
