"""子进程执行封装：统一超时、输出解码与 Windows 进程树终止。"""
from __future__ import annotations

import os
import queue
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Callable

from app.services import diagnostics


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0


@dataclass
class ProcResult:
    code: int | None
    output: str
    duration: float
    timed_out: bool
    command: str
    cleanup_stopped: bool = False

    @property
    def ok(self) -> bool:
        return self.code == 0 and not self.timed_out


def _kill_tree(pid: int) -> None:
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
                cwd: str | None = None, max_output: int = 8_000_000,
                cancel_event: threading.Event | None = None) -> ProcResult:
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
        if cancel_event is not None:
            diagnostics.error("启动 Blender 检测进程失败")
        return ProcResult(None, f"无法启动进程：{exc}", time.time() - started, False, printable)

    if cancel_event is not None:
        diagnostics.log("Blender 检测进程启动", PID=proc.pid)
    timed_out = False
    try:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if cancel_event is not None and cancel_event.is_set():
                raise subprocess.TimeoutExpired(cmd, timeout)
            try:
                out, _ = proc.communicate(timeout=remaining if cancel_event is None else min(0.3, remaining))
                break
            except subprocess.TimeoutExpired:
                if cancel_event is None or time.monotonic() >= deadline:
                    raise
    except subprocess.TimeoutExpired:
        timed_out = not (cancel_event is not None and cancel_event.is_set())
        if cancel_event is not None:
            diagnostics.log("请求终止检测进程", PID=proc.pid, 原因="超时" if timed_out else "用户取消")
        if proc.poll() is None:
            _kill_tree(proc.pid)
        try:
            out, _ = proc.communicate(timeout=8)
        except Exception:
            out = ""
        try:
            proc.kill()
        except Exception:
            pass
    if cancel_event is not None:
        diagnostics.log("Blender 检测进程返回", PID=proc.pid, 退出码=proc.returncode,
                        耗时秒=round(time.time() - started, 3))
    output = out or ""
    if len(output) > max_output:
        output = output[: max_output // 2] + "\n...（输出过长，已截断）...\n" + output[-max_output // 2:]
    return ProcResult(proc.returncode, output, time.time() - started, timed_out, printable)


def run_test_capture(cmd: list[str], *, timeout: float, env: dict[str, str], cwd: str,
                     cancel_event: threading.Event | None, result_ready: Callable[[], bool],
                     grace: float = 2.0, max_output: int = 8_000_000) -> ProcResult:
    """仅用于临时加载测试。按后台进程和结果文件判断进度，不等输出管道关闭。"""
    started = time.monotonic()
    printable = " ".join(shlex.quote(x) for x in cmd)
    merged = {**os.environ, "PYTHONIOENCODING": "utf-8", **env}
    # 插件启动的辅助程序可能继承输出句柄。文件捕获不依赖辅助程序关闭管道。
    with tempfile.TemporaryFile(mode="w+b") as output:
        try:
            proc = subprocess.Popen(cmd, cwd=cwd, env=merged, stdout=output,
                                    stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
        except OSError as exc:
            diagnostics.error("启动 Blender 检测进程失败")
            return ProcResult(None, f"无法启动进程：{exc}", time.monotonic()-started, False, printable)
        diagnostics.log("Blender 检测进程启动", PID=proc.pid, 模块=env.get("BM_TEST_MODULE"))
        deadline = time.monotonic() + timeout
        cleanup_deadline = None
        timed_out = stopped = False
        try:
            while proc.poll() is None:
                cancelled = cancel_event is not None and cancel_event.is_set()
                if not cancelled and result_ready() and cleanup_deadline is None:
                    cleanup_deadline = time.monotonic() + grace
                    diagnostics.log("检测已有结论，等待收尾", PID=proc.pid, 宽限秒=grace)
                remaining = (cleanup_deadline if cleanup_deadline is not None else deadline) - time.monotonic()
                if cancelled or remaining <= 0:
                    if proc.poll() is not None:
                        break
                    stopped = not cancelled and cleanup_deadline is not None
                    timed_out = not cancelled and not stopped
                    reason = "用户取消" if cancelled else ("收尾超时" if stopped else "加载超时")
                    diagnostics.log("请求终止检测进程", PID=proc.pid, 原因=reason)
                    if stopped:
                        # 已经获得结论，只结束本次创建的临时 Blender 实例。
                        proc.kill()
                    else:
                        _kill_tree(proc.pid)
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
                    break
                try:
                    proc.wait(timeout=min(0.1, remaining))
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2)
        duration = time.monotonic() - started
        diagnostics.log("Blender 检测进程返回", PID=proc.pid, 退出码=proc.returncode,
                        耗时秒=round(duration, 3), 收尾终止=stopped)
        size = output.seek(0, 2)
        output.seek(0)
        if size > max_output:
            data = output.read(max_output // 2)
            output.seek(size - max_output // 2)
            data += "\n...（输出过长，已截断）...\n".encode() + output.read(max_output // 2)
        else:
            data = output.read(max_output)
        return ProcResult(proc.returncode, data.decode("utf-8", errors="replace").replace("\r\n", "\n"),
                          duration, timed_out, printable, stopped)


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
