"""子进程执行封装：统一超时、输出解码与 Windows 进程树终止。"""
from __future__ import annotations

import os
import queue
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0


@dataclass
class ProcResult:
    code: int | None
    output: str
    duration: float
    timed_out: bool
    command: str

    @property
    def ok(self) -> bool:
        return self.code == 0 and not self.timed_out


def _kill_tree(pid: int) -> bool:
    if sys.platform.startswith("win"):
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW)
        except Exception:
            pass
    try:
        os.kill(pid, 9)
    except Exception:
        pass


def run_capture(cmd: list[str], timeout: float = 60, env: dict[str, str] | None = None,
                cwd: str | None = None, max_output: int = 8_000_000) -> ProcResult:
    """运行命令并合并 stdout/stderr。

    超时后会终止整个进程树，避免 Blender 子进程残留。
    """
    started = time.time()
    merged_env = os.environ.copy()
    merged_env["PYTHONIOENCODING"] = "utf-8"
    if env:
        merged_env.update({str(k): str(v) for k, v in env.items()})
    printable = " ".join(shlex.quote(x) for x in cmd)
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=cwd,
            env=merged_env,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as exc:
        return ProcResult(None, f"无法启动进程：{exc}", time.time() - started, False, printable)

    timed_out = False
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc.pid)
        try:
            out, _ = proc.communicate(timeout=8)
        except Exception:
            out = ""
        try:
            proc.kill()
        except Exception:
            pass
    output = out or ""
    if len(output) > max_output:
        output = output[: max_output // 2] + "\n...（输出过长，已截断）...\n" + output[-max_output // 2:]
    return ProcResult(proc.returncode, output, time.time() - started, timed_out, printable)


def run_capture_progress(cmd: list[str], timeout: float = 60,
                         on_line: Callable[[str], None] | None = None,
                         env: dict[str, str] | None = None, cwd: str | None = None,
                         max_output: int = 8_000_000) -> ProcResult:
    """运行命令并逐行回调输出，用于展示长时间任务的真实阶段。

    读取线程负责收行，主循环每 0.5 秒检查一次超时：即使子进程长时间没有输出，
    超时也能生效并终止整个进程树。
    """
    started = time.time()
    merged_env = os.environ.copy()
    merged_env["PYTHONIOENCODING"] = "utf-8"
    if env:
        merged_env.update({str(k): str(v) for k, v in env.items()})
    printable = " ".join(shlex.quote(x) for x in cmd)
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=cwd,
            env=merged_env,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as exc:
        return ProcResult(None, f"无法启动进程：{exc}", time.time() - started, False, printable)

    channel: "queue.Queue[str | None]" = queue.Queue()

    def _reader() -> None:
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    channel.put(line)
        except Exception:
            pass
        finally:
            channel.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    lines: list[str] = []
    timed_out = False
    stopped_early = False
    while True:
        try:
            item = channel.get(timeout=0.5)
        except queue.Empty:
            if timeout and time.time() - started > timeout:
                timed_out = True
                _kill_tree(proc.pid)
                break
            continue
        if item is None:
            break
        lines.append(item)
        if on_line is not None:
            try:
                # 回调返回 True 表示任务已拿到结果，立即结束子进程，
                # 不再等待 Blender 缓慢退出（部分插件会让后台 Blender 卡在退出阶段）
                if on_line(item.rstrip("\r\n")) is True:
                    stopped_early = True
                    _kill_tree(proc.pid)
                    break
            except Exception:
                pass
    try:
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    output = "".join(lines)
    if len(output) > max_output:
        output = output[: max_output // 2] + "\n...（输出过长，已截断）...\n" + output[-max_output // 2:]
    return ProcResult(proc.returncode, output, time.time() - started,
                      timed_out and not stopped_early, printable)
