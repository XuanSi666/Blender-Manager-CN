"""Windows 进程枚举：拿到正在运行的 blender.exe 的 PID 和真实可执行文件路径。

为什么不用 tasklist：
- tasklist 只给进程名，不能区分同时打开的多个 Blender 版本；
- 中文系统下 tasklist 输出编码不稳定，容易出现乱码/异常。

这里用 Toolhelp32 快照 + QueryFullProcessImageNameW，路径与 exe 精确比对，
并且只申请 PROCESS_QUERY_LIMITED_INFORMATION 权限，拿不到权限的进程直接跳过，
不会影响目标进程。
"""
from __future__ import annotations

import os
from typing import Any

MAX_PATH = 260
TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

__all__ = ["running_processes", "processes_for_exe", "pid_alive", "is_windows"]


def is_windows() -> bool:
    return os.name == "nt"


if is_windows():
    import ctypes
    from ctypes import wintypes

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * MAX_PATH),
        ]


def running_processes(name: str = "blender.exe") -> list[dict[str, Any]]:
    """返回 [{pid, name, exe}]，exe 取不到时为空字符串。"""
    if not is_windows():
        return []
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        return []
    entries: list[dict[str, Any]] = []
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        target = name.lower()
        while ok:
            exe_name = str(entry.szExeFile or "")
            if exe_name.lower() == target:
                pid = int(entry.th32ProcessID)
                entries.append({"pid": pid, "name": exe_name, "exe": _process_path(kernel32, pid)})
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    except Exception:
        return entries
    finally:
        try:
            kernel32.CloseHandle(snapshot)
        except Exception:
            pass
    return entries


def _process_path(kernel32, pid: int) -> str:
    import ctypes
    from ctypes import wintypes

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(MAX_PATH * 4)
        buffer = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return str(buffer.value or "")
        return ""
    except Exception:
        return ""
    finally:
        try:
            kernel32.CloseHandle(handle)
        except Exception:
            pass


def processes_for_exe(exe: str) -> list[dict[str, Any]]:
    """返回与本机某个 blender.exe 绝对路径匹配的运行中进程。"""
    if not exe:
        return []
    target = os.path.normcase(os.path.abspath(exe))
    matched = []
    for proc in running_processes("blender.exe"):
        path = proc.get("exe") or ""
        if path and os.path.normcase(os.path.abspath(path)) == target:
            matched.append(proc)
    return matched


def pid_alive(pid: int) -> bool:
    if not pid or not is_windows():
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True  # 拿不到退出码时按存活处理，避免误判
        return code.value == 259  # STILL_ACTIVE
    finally:
        try:
            kernel32.CloseHandle(handle)
        except Exception:
            pass
