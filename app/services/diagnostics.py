"""管家本地运行日志。逐条写入，界面停止响应时由 CPython 原生计时器写出线程栈。"""
from __future__ import annotations

import faulthandler
import os
import platform
import re
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

from app import config

_lock = threading.RLock()
_stream = None
_timer = None
_armed = False
_last_tick = 0.0
_session = None
_problem = ""
KEEP = 20


def folder() -> Path:
    return config.default_log_dir() / "manager"


def sessions() -> list[Path]:
    try:
        return sorted((p for p in folder().glob("manager_*.log")
                       if re.fullmatch(r"manager_\d{8}_\d{6}_\d{6}_\d+\.log", p.name)
                       and p.is_file() and not p.is_symlink()), reverse=True)
    except OSError:
        return []


def current():
    return _session


def problem():
    return _problem


def log(event: str, **fields):
    """只记录显式传入的诊断字段。日志写入失败不能中断原操作。"""
    global _problem
    with _lock:
        if _stream is None:
            return
        try:
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            thread = threading.current_thread().name
            details = " ".join(f"{k}={str(v)[:1200]}" for k, v in fields.items())
            text = f"{now} [{thread}] {event} {details}".rstrip()
            text = text.replace("\r", "\\r").replace("\n", "\\n")
            _stream.write((text + "\n").encode("utf-8", errors="backslashreplace"))
        except Exception as exc:
            _problem = str(exc)


def error(event: str, trace: str = ""):
    log(event, 异常=(trace or traceback.format_exc())[-1200:])


def start():
    global _stream, _session, _problem
    with _lock:
        if _stream is not None:
            return
        try:
            directory = folder()
            directory.mkdir(parents=True, exist_ok=True)
            name = datetime.now().strftime("manager_%Y%m%d_%H%M%S_%f_") + str(os.getpid()) + ".log"
            _stream = (directory / name).open("ab", buffering=0)
            _session = directory / name
            _problem = ""
        except OSError as exc:
            _problem = str(exc)
            return
        log("管家启动", 版本=config.APP_VERSION, PID=os.getpid(),
            Python=platform.python_version(), 便携=config.is_portable(),
            打包=bool(getattr(sys, "frozen", False)), 主线程=hex(threading.get_ident()))
        for old in sessions()[KEEP:]:
            if old != _session:
                try:
                    old.unlink()
                except OSError:
                    pass


def watch(app, seconds=12):
    """仅在独立进程入口启用。即使主线程持有 GIL，也能留下原生超时转储。"""
    from PySide6.QtCore import QTimer
    global _timer, _last_tick
    if _stream is None or _timer is not None:
        return
    _timer = QTimer(app)
    _timer.setInterval(min(2000, seconds * 250))
    _last_tick = time.monotonic()

    def heartbeat():
        global _last_tick, _armed
        now = time.monotonic()
        if now - _last_tick >= seconds:
            log("界面心跳恢复", 间隔秒=round(now - _last_tick, 2))
        _last_tick = now
        try:
            faulthandler.dump_traceback_later(seconds, repeat=False, file=_stream)
            _armed = True
        except Exception:
            _timer.stop()
            error("界面超时监测不可用")

    _timer.timeout.connect(heartbeat)
    log("界面监测启动", 阈值秒=seconds, 说明="Timeout 表示界面心跳中断，后附线程调用栈")
    heartbeat()
    if _armed:
        _timer.start()


def stop():
    global _stream, _timer, _armed, _session
    if _timer is not None:
        _timer.stop()
        _timer = None
    if _armed:
        faulthandler.cancel_dump_traceback_later()
        _armed = False
    with _lock:
        if _stream is not None:
            log("管家退出")
            _stream.close()
            _stream = None
            _session = None


def tail(path: Path, limit=128 * 1024) -> str:
    with path.open("rb") as handle:
        size = handle.seek(0, 2)
        handle.seek(max(0, size - limit))
        data = handle.read(limit)
    text = data.decode("utf-8", errors="replace")
    return ("（仅显示末尾内容，完整日志请打开目录查看）\n" if size > limit else "") + text
