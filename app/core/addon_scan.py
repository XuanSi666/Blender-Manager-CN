"""插件目录扫描与元信息解析（传统 Add-ons / 新版 Extensions / 单文件插件）。"""
from __future__ import annotations

import ast
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
import hashlib
import os
import re
import time
from pathlib import Path
from typing import Any, Iterable

try:
    import tomllib
except Exception:  # pragma: no cover - Python < 3.11
    tomllib = None  # type: ignore

from app.models import AddonInfo, BlenderVersion

CATEGORY_ZH = {
    "3D View": "3D 视图",
    "Add Mesh": "添加网格",
    "Add Object": "添加物体",
    "Animation": "动画",
    "Bake": "烘焙",
    "Camera": "摄像机",
    "Compositing": "合成",
    "Development": "开发",
    "Game Engine": "游戏引擎",
    "Geometry Nodes": "几何节点",
    "Grease Pencil": "蜡笔",
    "Import-Export": "导入导出",
    "Lighting": "灯光",
    "Material": "材质",
    "Mesh": "网格",
    "Modeling": "建模",
    "Node": "节点",
    "Object": "物体",
    "Paint": "绘制",
    "Physics": "物理",
    "Render": "渲染",
    "Rigging": "绑定",
    "Scene": "场景",
    "Sequencer": "序列编辑器",
    "System": "系统",
    "Text Editor": "文本编辑器",
    "Tracking": "跟踪",
    "User Interface": "界面",
    "UV": "UV",
    "Video Editing": "视频剪辑",
}

SKIP_DIR_NAMES = {"__pycache__", ".git", ".github", ".idea", ".vscode", "node_modules", "__MACOSX"}


def _read_text(path: Path, limit: int = 400_000) -> str:
    try:
        return path.read_text("utf-8", errors="ignore")[:limit]
    except Exception:
        return ""


def _parse_manifest(folder: Path) -> dict[str, Any]:
    manifest = folder / "blender_manifest.toml"
    if not manifest.exists():
        return {}
    if tomllib is None:
        return {"_error": "当前 Python 不支持 tomllib，无法解析 blender_manifest.toml"}
    try:
        data = tomllib.loads(_read_text(manifest, 200_000))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        return {"_error": f"清单解析失败：{exc}"}


def _parse_bl_info(py_file: Path) -> dict[str, Any]:
    """用 ast 读取 bl_info 字典，不执行插件代码。"""
    text = _read_text(py_file)
    if not text or "bl_info" not in text:
        return {}
    try:
        tree = ast.parse(text)
    except Exception:
        return {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id == "bl_info":
                try:
                    value = ast.literal_eval(node.value)
                    if isinstance(value, dict):
                        return value
                except Exception:
                    return {}
    return {}


def _join_version(value: Any) -> str:
    if not value:
        return ""
    if isinstance(value, (tuple, list)):
        return ".".join(str(x) for x in value)
    return str(value)


def _profile(path: Path, is_dir: bool, max_files: int = 250) -> tuple[str, int, int]:
    """一次遍历同时得到指纹、文件数与大小。

    B 盘上大量插件目录含成千上万个资产文件，全量遍历会让界面卡十几秒；
    这里最多统计 250 个文件，足以判断插件是否变化，也避免阻塞界面。
    """
    h = hashlib.sha1()
    count = 0
    size = 0
    try:
        if not is_dir:
            stat = path.stat()
            h.update(f"{path.name}:{stat.st_size}:{int(stat.st_mtime)}".encode())
            return h.hexdigest(), 1, stat.st_size
        for file in path.rglob("*"):
            if count >= max_files:
                break
            if not file.is_file():
                continue
            rel = file.relative_to(path)
            if any(part in SKIP_DIR_NAMES for part in rel.parts):
                continue
            try:
                stat = file.stat()
            except Exception:
                continue
            h.update(f"{rel.as_posix()}:{stat.st_size}:{int(stat.st_mtime)}".encode())
            count += 1
            size += stat.st_size
    except Exception:
        return "", count, size
    return h.hexdigest(), count, size


def _category(manifest: dict[str, Any], bl_info: dict[str, Any]) -> str:
    tags = manifest.get("tags") or []
    if isinstance(tags, list) and tags:
        first = str(tags[0])
        return CATEGORY_ZH.get(first, first)
    category = str(bl_info.get("category") or "").strip()
    if category:
        return CATEGORY_ZH.get(category, category)
    return "未分类"


def parse_addon_folder(folder: Path, kind: str, module: str, repo: str = "",
                       readonly: bool = False) -> AddonInfo:
    manifest = _parse_manifest(folder)
    bl_info = _parse_bl_info(folder / "__init__.py")
    name = str(manifest.get("name") or bl_info.get("name") or folder.name)
    version = str(manifest.get("version") or _join_version(bl_info.get("version")) or "未知")
    author = str(manifest.get("maintainer") or bl_info.get("author") or "")
    description = str(manifest.get("tagline") or bl_info.get("description") or "")
    source = "扩展清单" if manifest and not manifest.get("_error") else ("bl_info" if bl_info else "未声明")
    if manifest.get("_error"):
        source = str(manifest["_error"])
    fingerprint, files, size = _profile(folder, True)
    tags = manifest.get("tags") if isinstance(manifest.get("tags"), list) else []
    return AddonInfo(
        name=name,
        module=module,
        path=str(folder),
        kind=kind,
        version=version,
        author=author,
        description=description,
        category=_category(manifest, bl_info),
        tags=[str(x) for x in tags],
        blender_min=str(manifest.get("blender_version_min") or _join_version(bl_info.get("blender")) or "") or None,
        blender_max=str(manifest.get("blender_version_max") or "") or None,
        source=source,
        is_dir=True,
        readonly=readonly,
        repo=repo,
        has_manifest=bool(manifest) and not manifest.get("_error"),
        has_bl_info=bool(bl_info),
        file_count=files,
        size_bytes=size,
        fingerprint=fingerprint,
        extra={
            "manifest_id": str(manifest.get("id", "")),
            "license": manifest.get("license", []),
            "permissions": manifest.get("permissions", {}),
            "manifest_error": manifest.get("_error", ""),
        },
    )


def parse_addon_file(py_file: Path, readonly: bool = False) -> AddonInfo:
    bl_info = _parse_bl_info(py_file)
    fingerprint, files, size = _profile(py_file, False)
    return AddonInfo(
        name=str(bl_info.get("name") or py_file.stem),
        module=py_file.stem,
        path=str(py_file),
        kind="module",
        version=str(_join_version(bl_info.get("version")) or "未知"),
        author=str(bl_info.get("author") or ""),
        description=str(bl_info.get("description") or ""),
        category=_category({}, bl_info),
        blender_min=str(_join_version(bl_info.get("blender")) or "") or None,
        blender_max=None,
        source="bl_info" if bl_info else "未声明",
        is_dir=False,
        readonly=readonly,
        has_bl_info=bool(bl_info),
        file_count=files,
        size_bytes=size,
        fingerprint=fingerprint,
    )


def _legacy_roots(version: BlenderVersion, extra_dirs: Iterable[str]) -> list[tuple[Path, bool]]:
    roots: list[tuple[Path, bool]] = []
    if version.addons_dir:
        roots.append((Path(version.addons_dir), False))
    for bundled in version.bundled_addons:
        if bundled and Path(bundled).exists():
            roots.append((Path(bundled), True))
    # 3.6 便携版把用户目录放在安装目录内，避免重复
    seen = {str(p.resolve()).lower() for p, _ in roots}
    for raw in extra_dirs:
        if not raw:
            continue
        path = Path(raw)
        if not path.exists():
            continue
        if path.name.lower() != "addons" and (path / "addons").is_dir():
            path = path / "addons"
        key = str(path.resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        roots.append((path, False))
    return roots


def _extension_roots(version: BlenderVersion) -> list[tuple[str, str, Path, bool]]:
    """返回 (repo module, repo 显示名, 目录, 只读)。"""
    roots: list[tuple[str, str, Path, bool]] = []
    seen: set[str] = set()
    for module, directory in (version.repo_dirs or {}).items():
        path = Path(directory)
        if path.exists():
            readonly = module in {"system", "blender_org"}
            roots.append((module, version.repo_names.get(module, module), path, readonly))
            seen.add(str(path.resolve()).lower())
    # 即使偏好里的仓库信息缺少 user_default，也要扫描默认用户扩展目录
    if version.extensions_dir:
        path = Path(version.extensions_dir)
        key = str(path.resolve()).lower()
        if path.exists() and key not in seen:
            roots.append(("user_default", version.repo_names.get("user_default", "User Default"),
                          path, False))
    return roots


# 批次范围内复用共享目录的解析，退出扫描即释放，不跨线程或批次复用。
_scan_cache = ContextVar("scan_cache", default=None)


@contextmanager
def shared_scan():
    token = _scan_cache.set({})
    try:
        yield
    finally:
        _scan_cache.reset(token)


def _legacy_info(entry, module, readonly, directory):
    cache = _scan_cache.get()
    key = (entry, module, readonly, directory)
    if cache is not None and key in cache:
        return cache[key]
    info = (parse_addon_folder(entry, "legacy", module, readonly=readonly)
            if directory else parse_addon_file(entry, readonly=readonly))
    if cache is not None:
        cache[key] = info
    return info


def scan_version(version: BlenderVersion, extra_dirs: Iterable[str] = (), include_bundled: bool = True, *, duplicates: bool = False) -> list[AddonInfo]:
    addons: list[AddonInfo] = []
    seen_modules: set[str] = set()

    # 标记额外目录来源，不改变共享解析缓存和其他版本的同路径对象。
    local = {Path(d) for d in [version.addons_dir, *version.bundled_addons] if d}
    for root, readonly in _legacy_roots(version, extra_dirs):
        if not root.exists() or not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except Exception:
            continue
        for entry in entries:
            if entry.name.startswith(".") or entry.name in SKIP_DIR_NAMES:
                continue
            try:
                if entry.is_dir():
                    module = entry.name
                    if not duplicates and module in seen_modules:
                        continue
                    if (entry / "blender_manifest.toml").exists():
                        continue  # 由扩展仓库处理
                    if not (entry / "__init__.py").exists():
                        continue
                    info = _legacy_info(entry, module, readonly, True)
                elif entry.is_file() and entry.suffix.lower() == ".py" and entry.name != "__init__.py":
                    module = entry.stem
                    if not duplicates and module in seen_modules:
                        continue
                    info = _legacy_info(entry, module, readonly, False)
                else:
                    continue
            except Exception:
                continue
            if root not in local:
                info = replace(info, extra={**info.extra, "shared_only": True})
            seen_modules.add(module)
            addons.append(info)

    for repo_module, repo_name, repo_dir, readonly in _extension_roots(version):
        try:
            entries = list(repo_dir.iterdir())
        except Exception:
            continue
        for entry in entries:
            if not entry.is_dir() or entry.name.startswith(".") or entry.name in SKIP_DIR_NAMES:
                continue
            if not (entry / "blender_manifest.toml").exists():
                continue
            manifest = _parse_manifest(entry)
            package = str(manifest.get("id") or entry.name)
            if not re.fullmatch(r"[A-Za-z0-9_]+", package):
                package = entry.name
            module = f"bl_ext.{repo_module}.{package}"
            if not duplicates and module in seen_modules:
                continue
            info = parse_addon_folder(entry, "extension", module, repo=repo_module, readonly=readonly)
            info.extra["repo_name"] = repo_name
            seen_modules.add(module)
            addons.append(info)

    if not include_bundled:
        addons = [a for a in addons if not a.readonly]
    return sorted(addons, key=lambda a: (a.name.lower(), a.module.lower()))


def installed_only(items):
    return [a for a in items if not a.extra.get("shared_only")]


def preview_addon(path: str | Path) -> AddonInfo | None:
    p = Path(path)
    if p.is_file() and p.suffix.lower() == ".py":
        return parse_addon_file(p)
    if p.is_dir():
        if (p / "blender_manifest.toml").exists():
            return parse_addon_folder(p, "extension", p.name)
        return parse_addon_folder(p, "legacy", p.name)
    return None


def scan_root_quick(path: str | Path) -> int:
    """统计目录下可识别插件数量（用于设置页提示）。"""
    p = Path(path)
    if not p.exists() or not p.is_dir():
        return 0
    count = 0
    for entry in p.iterdir():
        if entry.is_dir() and ((entry / "__init__.py").exists() or (entry / "blender_manifest.toml").exists()):
            count += 1
        elif entry.is_file() and entry.suffix == ".py":
            count += 1
    return count
