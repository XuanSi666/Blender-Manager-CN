"""读取 Blender 偏好文件中的"已启用插件"列表。

为什么读取 userpref.blend，而不是启动 Blender？
- 用户可能启用了几十个第三方插件，正常启动会全部加载，耗时不可控（本项目实测可达数分钟）；
- 测试与状态展示必须快速、无副作用。
userpref.blend 在本项目实测为未压缩的 .blend 文件，启用插件模块名以 NUL 结尾的字符串
保存在 Addon 结构里，可以直接检索。

局限：
- 若文件为压缩格式，无法解析，会返回"状态未知"；
- 极少数插件名可能同时出现在其他偏好数据中，因此界面上会注明"以 Blender 实际为准"。
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from app.models import BlenderVersion

UNKNOWN = "unknown"
OK = "ok"
MISSING = "missing"
COMPRESSED = "compressed"


@dataclass
class EnabledState:
    enabled: dict[str, bool] = field(default_factory=dict)
    status: str = UNKNOWN
    note: str = ""
    prefs_path: str = ""
    mtime: float = 0.0
    size: int = 0

    def is_enabled(self, module: str) -> bool | None:
        if self.status != OK:
            return None
        return bool(self.enabled.get(module))


def prefs_file(version: BlenderVersion) -> Path | None:
    if version.config_dir:
        candidate = Path(version.config_dir) / "userpref.blend"
        if candidate.exists():
            return candidate
    return None


def _load_raw(path: Path) -> tuple[bytes | None, str, str]:
    """返回 (bytes, status, note)。"""
    try:
        raw = path.read_bytes()
    except Exception as exc:
        return None, UNKNOWN, f"无法读取偏好文件：{exc}"
    if not raw:
        return None, MISSING, "偏好文件为空"
    if not raw.startswith(b"BLENDER"):
        return None, COMPRESSED, "偏好文件为压缩格式，无法直接读取启用状态"
    return raw, OK, ""


def _match(raw: bytes, module: str) -> bool:
    if not module:
        return False
    name = module.encode("utf-8", errors="ignore")[:63]
    return raw.find(name + b"\x00") != -1


def read_enabled(version: BlenderVersion, modules: Iterable[str]) -> EnabledState:
    path = prefs_file(version)
    if path is None:
        return EnabledState(enabled={m: False for m in modules}, status=MISSING,
                            note="尚未生成 userpref.blend，视为所有插件未启用")
    try:
        mtime = path.stat().st_mtime
        size = path.stat().st_size
    except Exception:
        mtime = 0
        size = 0
    raw, status, note = _load_raw(path)
    if raw is None:
        return EnabledState(enabled={}, status=status, note=note, prefs_path=str(path),
                            mtime=mtime, size=size)
    enabled = {m: _match(raw, m) for m in modules}
    return EnabledState(enabled=enabled, status=OK, note="", prefs_path=str(path),
                        mtime=mtime, size=size)


def blender_running() -> bool:
    """检测本机是否有 Blender 进程。用于提示“Blender 未保存偏好时读不到新状态”。"""
    if os.name != "nt":
        return False
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq blender.exe", "/FO", "CSV"],
            capture_output=True, timeout=3, creationflags=flags,
        ).stdout.lower()
        return b"blender.exe" in out
    except Exception:
        return False


def cached_read_enabled(version: BlenderVersion, modules: Iterable[str], cache: dict) -> EnabledState:
    """按 prefs 文件修改时间缓存，避免每次刷新重读大文件。"""
    path = prefs_file(version)
    key = str(version.exe).lower()
    if path is None:
        return read_enabled(version, modules)
    try:
        mtime = path.stat().st_mtime
        size = path.stat().st_size
    except Exception:
        return read_enabled(version, modules)
    stamp = (mtime, size)
    hit = cache.get(key)
    if hit and hit[0] == stamp:
        state: EnabledState = hit[1]
        if set(state.enabled) >= set(modules):
            return state
    state = read_enabled(version, modules)
    cache[key] = (stamp, state)
    return state
