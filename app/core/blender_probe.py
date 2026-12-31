"""Blender 版本探测：调用 blender.exe 的 --background --factory-startup 模式，
读取版本、Python 版本、用户配置目录、插件目录与 Extensions 仓库位置。

使用 --factory-startup 的原因：
- 用户可能启用了大量第三方插件，正常启动会加载全部插件，耗时不可控，甚至卡住；
- 探测只需要路径信息，不需要加载任何插件。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from app.core.process import run_capture
from app.models import BlenderVersion, new_id

PROBE_EXPR = r"""
import bpy, sys, json, os
info = {
    "version": bpy.app.version_string,
    "version_tuple": list(bpy.app.version),
    "python_version": sys.version.split()[0],
    "binary_path": bpy.app.binary_path,
    "addons_dir": bpy.utils.user_resource('SCRIPTS', path='addons'),
    "scripts_dir": bpy.utils.user_resource('SCRIPTS'),
}
try:
    info["config_dir"] = bpy.utils.user_resource('CONFIG')
except Exception:
    info["config_dir"] = ""
try:
    info["extensions_dir"] = bpy.utils.user_resource('EXTENSIONS', path='user_default')
except Exception:
    info["extensions_dir"] = ""
repos = []
try:
    for r in bpy.context.preferences.extensions.repos:
        repos.append({"module": getattr(r, "module", ""), "dir": getattr(r, "directory", ""), "name": r.name})
except Exception:
    repos = []
info["repos"] = repos
major, minor = bpy.app.version[0], bpy.app.version[1]
root = os.path.dirname(bpy.app.binary_path)
info["bundled_addons"] = [
    os.path.join(root, "%d.%d" % (major, minor), "scripts", "addons"),
    os.path.join(root, "%d.%d" % (major, minor), "scripts", "addons_core"),
]
info["bundled_extensions"] = [os.path.join(root, "%d.%d" % (major, minor), "extensions", "system")]
print("BM_PROBE=" + json.dumps(info, ensure_ascii=False))
"""

BAD_FOLDER_WORDS = {"datafiles", "python", "scripts", "modules", "presets", "config", "backup", "备份", "addons", "extensions"}


def version_from_folder(exe: Path) -> str:
    parts = [p for p in [exe.parent.name, exe.parent.parent.name if exe.parent.parent else ""] if p]
    for part in parts:
        m = re.search(r"(\d+\.\d+(?:\.\d+)?)", part.replace("blender-", "").replace("Blender ", ""))
        if m:
            return m.group(1)
    return "版本未知"


def probe_blender(exe: str | Path, timeout: float = 45) -> dict[str, Any]:
    exe_path = Path(exe)
    result: dict[str, Any] = {
        "version": "版本未知",
        "verified": False,
        "exe": str(exe_path),
        "version_tuple": [],
        "python_version": "",
        "addons_dir": "",
        "scripts_dir": "",
        "config_dir": "",
        "extensions_dir": "",
        "repo_dirs": {},
        "repo_names": {},
        "bundled_addons": [],
        "bundled_extensions": [],
        "detected_at": 0,
        "note": "",
        "probe_log": "",
    }
    if not exe_path.exists():
        result["note"] = "可执行文件不存在"
        return result
    if exe_path.suffix.lower() != ".exe":
        result["note"] = "不是 Windows 可执行文件"
        return result

    proc = run_capture([str(exe_path), "--background", "--factory-startup", "--python-expr", PROBE_EXPR],
                       timeout=timeout, cwd=str(exe_path.parent))
    result["detected_at"] = time.time()
    payload = None
    for line in proc.output.splitlines():
        if line.startswith("BM_PROBE="):
            try:
                payload = json.loads(line[len("BM_PROBE="):])
            except Exception:
                payload = None
    result["probe_log"] = proc.output[-4000:]

    if payload:
        result.update({
            "version": str(payload.get("version") or "版本未知").strip(),
            "verified": True,
            "version_tuple": [int(x) for x in payload.get("version_tuple", [])][:3],
            "python_version": str(payload.get("python_version", "")),
            "addons_dir": str(payload.get("addons_dir", "")),
            "scripts_dir": str(payload.get("scripts_dir", "")),
            "config_dir": str(payload.get("config_dir", "")),
            "extensions_dir": str(payload.get("extensions_dir", "")),
            "bundled_addons": [str(x) for x in payload.get("bundled_addons", [])],
            "bundled_extensions": [str(x) for x in payload.get("bundled_extensions", [])],
            "note": "",
        })
        repo_dirs: dict[str, str] = {}
        repo_names: dict[str, str] = {}
        for repo in payload.get("repos", []):
            module = str(repo.get("module", ""))
            directory = str(repo.get("dir", ""))
            if module and directory:
                repo_dirs[module] = directory
                repo_names[module] = str(repo.get("name", module))
        result["repo_dirs"] = repo_dirs
        result["repo_names"] = repo_names
    else:
        result["version"] = version_from_folder(exe_path)
        result["verified"] = False
        if proc.timed_out:
            result["note"] = f"探测超时（{int(timeout)} 秒），版本来自目录名推测，未验证"
        else:
            result["note"] = "Blender 未返回版本信息，版本来自目录名推测，未验证"
        result["addons_dir"] = str(_fallback_config_dir(result["version"]) / "scripts" / "addons")
        result["extensions_dir"] = str(_fallback_config_dir(result["version"]) / "extensions" / "user_default")
        result["config_dir"] = str(_fallback_config_dir(result["version"]))
    return result


def _fallback_config_dir(version: str) -> Path:
    appdata = Path(os.environ.get("APPDATA", str(Path.home())))
    parts = re.findall(r"\d+", str(version))
    name = ".".join(parts[:2]) if len(parts) >= 2 else str(version)
    return appdata / "Blender Foundation" / "Blender" / name


def probe_to_version(info: dict[str, Any], existing_uid: str = "") -> BlenderVersion:
    return BlenderVersion(
        version=info["version"],
        exe=info["exe"],
        verified=bool(info.get("verified")),
        uid=existing_uid or new_id(),
        version_tuple=list(info.get("version_tuple", [])),
        python_version=info.get("python_version", ""),
        addons_dir=info.get("addons_dir", ""),
        extensions_dir=info.get("extensions_dir", ""),
        config_dir=info.get("config_dir", ""),
        scripts_dir=info.get("scripts_dir", ""),
        repo_dirs=dict(info.get("repo_dirs", {})),
        repo_names=dict(info.get("repo_names", {})),
        bundled_addons=list(info.get("bundled_addons", [])),
        bundled_extensions=list(info.get("bundled_extensions", [])),
        detected_at=float(info.get("detected_at") or 0),
        note=info.get("note", ""),
    )


def find_blender_exes(root: str | Path, max_depth: int = 4, limit: int = 60) -> list[Path]:
    """在目录下查找 blender.exe，限制深度与数量，避免扫描整个硬盘。"""
    base = Path(root)
    if not base.exists():
        return []
    found: list[Path] = []
    base_depth = len(base.parts)
    for current, dirs, files in os.walk(base):
        current_path = Path(current)
        depth = len(current_path.parts) - base_depth
        if depth >= max_depth:
            dirs[:] = []
        dirs[:] = [
            d for d in dirs
            if d.lower() not in {"__pycache__", ".git", "datafiles", "python", "modules", "backup", "备份", "cache", "temp"}
            and not d.startswith(".")
        ]
        for name in files:
            if name.lower() == "blender.exe":
                found.append(current_path / name)
                if len(found) >= limit:
                    return found
    return found
