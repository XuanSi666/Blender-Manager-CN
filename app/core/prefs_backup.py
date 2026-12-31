"""Blender 偏好设置与插件状态的本地快照。

为什么需要：
- 便携版 Blender 解压即用，一旦误换成不兼容的版本，userpref.blend 里的
  偏好设置、已装插件清单与各插件自己的设置都会一起失效；
- 用户往往记不清自己装过哪些插件。

快照结构（ZIP）：
    manifest.json   # 创建时间、版本、插件安装/启用清单、签名
    userpref.blend  # 完整的 Blender 用户偏好文件（含插件设置）

约束：
- 只读写本地文件，不联网；
- 只有在相关设置发生变化时才创建快照（由 signature 判断）；
- 默认保留策略：每个版本最多 keep 份，超过 30 天或超过数量自动删除；
- 保险：某个版本 30 天没有新的设置变化时，把最新快照标记为永久，永不自动删除。
"""
from __future__ import annotations

import tempfile
from app.core.file_ops import serialized, replace_item

import hashlib
import json
import os
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Iterable

from app.core import addon_scan, prefs_state
from app.core.process import run_capture_progress
from app.models import BlenderVersion, new_id

RETENTION_DAYS = 30
DEFAULT_KEEP = 10
MANIFEST_NAME = "manifest.json"
PREFS_NAME = "userpref.blend"


def snapshot_root(store) -> Path:
    """快照目录：与 manager.json 放在同一数据目录，方便整体搬迁。"""
    return Path(store.path).parent / "snapshots"


def index_path(store) -> Path:
    return snapshot_root(store) / "index.json"


def load_index(store) -> list[dict[str, Any]]:
    path = index_path(store)
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text("utf-8"))
    except Exception:
        return []
    items = raw.get("snapshots") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    rows = [item for item in items if isinstance(item, dict)]
    for row in rows:
        p = Path(row.get("archive_path") or "")
        if p.parent.name == "snapshots" and p.suffix.lower() == ".zip":
            row["archive_path"] = str(path.parent / p.name)
    return rows


def save_index(store, items: list[dict[str, Any]]) -> None:
    path = index_path(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"snapshots": items}, ensure_ascii=False, indent=2), "utf-8")
    os.replace(tmp, path)


def list_snapshots(store, exe: str = "") -> list[dict[str, Any]]:
    items = load_index(store)
    if exe:
        key = exe.lower()
        items = [item for item in items if str(item.get("exe", "")).lower() == key]
    return sorted(items, key=lambda item: float(item.get("created_at", 0) or 0), reverse=True)


def load_snapshot_changes(record: dict[str, Any]) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """读取快照里保存的设置修改清单。

    返回 (状态, 修改项, manifest)。旧快照没有记录差异清单时状态为
    not_collected，只能整份恢复。
    """
    archive = Path(str(record.get("archive_path") or ""))
    if not archive.is_file():
        return "missing", [], {}
    try:
        with zipfile.ZipFile(archive) as bundle:
            try:
                manifest = json.loads(bundle.read(MANIFEST_NAME).decode("utf-8"))
            except KeyError:
                manifest = {}
    except Exception:
        return "missing", [], {}
    diff = manifest.get("preference_diff") or {}
    if not isinstance(diff, dict):
        return "not_collected", [], manifest
    changes = [item for item in (diff.get("changes") or []) if isinstance(item, dict)]
    status = str(diff.get("status") or "")
    if changes:
        return status or "collected", changes, manifest
    return status or "not_collected", [], manifest


def _file_hash(path: Path) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


SIGNATURE_CACHE_TTL = 2.0
SIGNATURE_MAX_FILES = 400
SIGNATURE_MAX_HASH_BYTES = 2 * 1024 * 1024
SIGNATURE_SKIP_PARTS = {"__pycache__", ".git", ".github", ".idea", ".vscode",
                        "node_modules", "__MACOSX", ".DS_Store", "Thumbs.db"}
SIGNATURE_IMPORTANT = {"__init__.py", "blender_manifest.toml", "pyproject.toml",
                       "manifest.json", "setup.py"}

# path -> (quick_stamp, digest, computed_at)
_SIGNATURE_CACHE: dict[str, tuple[str, str, float]] = {}


def clear_signature_cache() -> None:
    _SIGNATURE_CACHE.clear()


def _cache_key(path: Path) -> str:
    try:
        return os.path.normcase(str(path.resolve()))
    except Exception:
        return os.path.normcase(str(path))


def _quick_stamp(path: Path) -> str:
    """轻量标记：目录修改时间 + 根目录重要文件的大小/修改时间。

    用于在短时间内复用缓存，同时保证 __init__.py、清单等关键文件
    一被修改就立刻重算指纹。
    """
    try:
        stat = path.stat()
        if not path.is_dir():
            return f"{stat.st_size}:{stat.st_mtime_ns}"
        parts = [str(stat.st_mtime_ns)]
        try:
            for child in sorted(path.iterdir(), key=lambda p: p.name.lower()):
                if child.is_file() and (
                        child.name in SIGNATURE_IMPORTANT or child.suffix.lower() == ".py"):
                    info = child.stat()
                    parts.append(f"{child.name}:{info.st_size}:{info.st_mtime_ns}")
        except Exception:
            pass
        return "|".join(parts)
    except Exception:
        return ""


def _entry_digest(path: Path) -> str:
    """单个插件条目（目录或 .py 文件）的分层指纹。

    层级：相对路径 + 文件大小 + 文件修改时间 + 重要文件内容哈希。
    大型插件目录最多统计 400 个文件，避免明显拖慢快照检测。
    """
    digest = hashlib.sha1()
    try:
        if not path.is_dir():
            stat = path.stat()
            digest.update(f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8"))
            if path.suffix.lower() == ".py" and stat.st_size <= SIGNATURE_MAX_HASH_BYTES:
                try:
                    digest.update(_file_hash(path).encode("ascii"))
                except Exception:
                    pass
            return digest.hexdigest()

        count = 0
        for current, dirs, files in os.walk(path):
            dirs[:] = sorted(
                (name for name in dirs if name not in SIGNATURE_SKIP_PARTS and not name.startswith(".")),
                key=str.lower)
            for name in sorted(files, key=str.lower):
                if name in SIGNATURE_SKIP_PARTS:
                    continue
                file = Path(current) / name
                try:
                    stat = file.stat()
                except Exception:
                    continue
                rel = file.relative_to(path).as_posix()
                digest.update(f"{rel}:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8"))
                important = name in SIGNATURE_IMPORTANT or (
                    file.parent == path and file.suffix.lower() == ".py")
                if important and stat.st_size <= SIGNATURE_MAX_HASH_BYTES:
                    try:
                        digest.update(_file_hash(file).encode("ascii"))
                    except Exception:
                        pass
                count += 1
                if count >= SIGNATURE_MAX_FILES:
                    break
            if count >= SIGNATURE_MAX_FILES:
                break
        return digest.hexdigest()
    except Exception:
        return ""


def _root_digest(root: Path) -> str:
    digest = hashlib.sha1()
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except Exception:
        return ""
    for entry in entries:
        if entry.name.startswith(".") or entry.name in SIGNATURE_SKIP_PARTS:
            continue
        key = _cache_key(entry)
        stamp = _quick_stamp(entry)
        now = time.time()
        hit = _SIGNATURE_CACHE.get(key)
        if hit and hit[0] == stamp and now - hit[2] < SIGNATURE_CACHE_TTL:
            value = hit[1]
        else:
            value = _entry_digest(entry)
            _SIGNATURE_CACHE[key] = (stamp, value, now)
        digest.update(f"{entry.name}:{value}".encode("utf-8"))
    return digest.hexdigest()


def signature(version: BlenderVersion, extra_dirs: Iterable[str] = ()) -> str:
    """设置指纹：偏好文件内容 + 每个插件条目的分层指纹。

    旧实现只看插件根目录的修改时间，插件内部文件被修改时无法发现。
    现在逐项检查：相对路径、文件大小、文件修改时间、重要文件内容哈希；
    自定义目录与多版本共享目录同样纳入。短时间重复调用走缓存。
    """
    parts: list[str] = []
    prefs = prefs_state.prefs_file(version)
    if prefs is not None:
        try:
            parts.append(f"prefs:{_file_hash(prefs)}:{prefs.stat().st_size}")
        except Exception:
            parts.append("prefs:unreadable")
    else:
        parts.append("prefs:none")

    targets: list[tuple[str, str]] = [
        ("addons", version.addons_dir),
        ("extensions", version.extensions_dir),
    ]
    for key, raw in (version.repo_dirs or {}).items():
        targets.append((f"repo:{key}", raw))
    for raw in extra_dirs:
        targets.append(("extra", raw))
    for raw in version.bundled_addons:
        targets.append(("bundled", raw))

    seen: set[str] = set()
    for label, raw in targets:
        if not raw:
            continue
        path = Path(raw)
        if not path.is_dir():
            continue
        key = _cache_key(path)
        if key in seen:
            continue
        seen.add(key)
        digest = _root_digest(path)
        if digest:
            parts.append(f"{label}:{digest}")
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()


def _safe(text: str) -> str:
    keep = []
    for ch in str(text):
        keep.append(ch if (ch.isalnum() or ch in "._-") else "_")
    return ("".join(keep).strip("_") or "blender")[:40]


def _inside_install(raw_path: str, install_root: Path) -> bool:
    """插件文件是否位于 Blender 安装目录内（替换安装目录时会被一起删掉）。"""
    try:
        path = Path(raw_path).resolve()
        root = install_root.resolve()
    except Exception:
        return False
    return path == root or root in path.parents


def _addon_category(addon, inside: bool) -> str:
    """插件来源分类：
    - builtin：Blender 自带，无需备份；
    - online：来自 Blender 官方在线扩展库，恢复后可在“获取扩展”重新搜索安装；
    - local：第三方本地插件且位于安装目录内，替换安装目录会丢失，需要备份；
    - safe：位于用户目录或自定义目录，替换 Blender 程序不受影响。
    """
    repo = (addon.repo or "").lower()
    if repo == "blender_org":
        return "online"
    if addon.readonly:
        return "builtin"
    return "local" if inside else "safe"


ENV_SCHEMA_VERSION = 1


def _norm_path(raw: str | Path) -> str:
    try:
        return os.path.normcase(str(Path(raw).resolve()))
    except Exception:
        return os.path.normcase(str(raw))


def _is_under(raw: str | Path, root: str | Path) -> bool:
    try:
        path = Path(raw).resolve()
        base = Path(root).resolve()
    except Exception:
        return False
    return path == base or base in path.parents


def _shared_roots(extra_dirs: Iterable[str] = (), shared_dirs: Iterable[str] = ()) -> list[Path]:
    roots: list[Path] = []
    seen: set[str] = set()

    def add(raw: str) -> None:
        if not raw:
            return
        path = Path(raw)
        key = _norm_path(path)
        if key not in seen:
            seen.add(key)
            roots.append(path)

    for raw in shared_dirs:
        add(str(raw))
    try:
        from app.config import common_shared_addon_dirs as _common

        for raw in _common():
            add(str(raw))
    except Exception:
        pass
    return roots


def _classify_with_roots(addon, version: BlenderVersion,
                         shared_roots: list[Path],
                         custom_roots: list[str]) -> str:
    repo = (addon.repo or "").lower()
    if repo == "blender_org":
        return "online"
    if addon.readonly:
        return "builtin"

    path = addon.path
    for root in shared_roots:
        if _is_under(path, root):
            return "shared"
    for raw in custom_roots:
        if _is_under(path, raw):
            return "custom"

    if version.exe and _is_under(path, Path(version.exe).parent):
        return "install"

    user_roots = [version.config_dir, version.scripts_dir, version.addons_dir,
                  version.extensions_dir, *list((version.repo_dirs or {}).values())]
    for raw in user_roots:
        if raw and _is_under(path, raw):
            return "user"

    try:
        drive = Path(path).drive.lower()
    except Exception:
        drive = ""
    lowered = str(path).lower()
    if drive.startswith("c") and ("program files" in lowered or "blender foundation" in lowered):
        return "default_c"
    return "custom"


def _roots_for_classification(extra_dirs: Iterable[str],
                              shared_dirs: Iterable[str]) -> tuple[list[Path], list[str]]:
    extras = [str(raw) for raw in extra_dirs if raw]
    shared_roots = _shared_roots(extras, shared_dirs)
    shared_keys = {_norm_path(root) for root in shared_roots}
    custom_roots = [raw for raw in extras if _norm_path(raw) not in shared_keys]
    return shared_roots, custom_roots


def classify_addon_path(addon, version: BlenderVersion,
                        extra_dirs: Iterable[str] = (),
                        shared_dirs: Iterable[str] = ()) -> str:
    """区分插件文件来源：shared / custom / install / user / default_c / builtin / online。"""
    shared_roots, custom_roots = _roots_for_classification(extra_dirs, shared_dirs)
    return _classify_with_roots(addon, version, shared_roots, custom_roots)


def collect_environment_items(addons: Iterable, version: BlenderVersion,
                              extra_dirs: Iterable[str] = (),
                              shared_dirs: Iterable[str] = (),
                              archive_prefix: str = "addons") -> list[dict[str, Any]]:
    """生成完整环境快照的插件清单；同一真实路径（共享插件）只打包一次。"""
    from app.core.installer import install_root

    shared_roots, custom_roots = _roots_for_classification(extra_dirs, shared_dirs)
    items: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    for addon in addons:
        category = _classify_with_roots(addon, version, shared_roots, custom_roots)
        if category in {"builtin", "online"}:
            continue
        real = _norm_path(addon.path)
        if real in seen:
            seen[real].setdefault("aliases", []).append(addon.module)
            continue
        folder_name = Path(addon.path).name
        if category == "shared":
            target_path = str(addon.path)
        else:
            try:
                target_path = str(install_root(version, addon.kind, "auto") / folder_name)
            except Exception:
                target_path = str(Path(version.addons_dir or "") / folder_name)
        item = {
            "module": addon.module,
            "name": addon.name,
            "version": addon.version,
            "kind": addon.kind,
            "category": category,
            "shared": category == "shared",
            "blender_version": version.version,
            "source_path": str(addon.path),
            "target_path": target_path,
            "folder_name": folder_name,
            "is_dir": bool(addon.is_dir),
            "aliases": [],
            "payload_prefix": f"{archive_prefix}/{len(items) + 1:03d}_{category}_{_safe(addon.module)}",
            "file_count": 0,
            "size_bytes": 0,
            "content_hash": "",
        }
        seen[real] = item
        items.append(item)
    return items


def _zip_entry(zf: zipfile.ZipFile, source: Path, prefix: str) -> tuple[int, int, str]:
    """把单个插件目录/文件写入 ZIP，返回 (文件数, 原始大小, 内容哈希)。"""
    digest = hashlib.sha1()
    count = 0
    size = 0
    if source.is_file():
        arc = f"{prefix}/{source.name}"
        zf.write(source, arc)
        info = source.stat()
        digest.update(f"{source.name}:{info.st_size}".encode("utf-8"))
        return 1, info.st_size, digest.hexdigest()
    for current, dirs, files in os.walk(source):
        dirs[:] = sorted(
            (name for name in dirs
             if name not in SIGNATURE_SKIP_PARTS and not name.startswith(".")),
            key=str.lower)
        for name in sorted(files, key=str.lower):
            if name in SIGNATURE_SKIP_PARTS:
                continue
            file = Path(current) / name
            if not file.is_file():
                continue
            rel = file.relative_to(source).as_posix()
            try:
                info = file.stat()
            except Exception:
                continue
            zf.write(file, f"{prefix}/{rel}")
            digest.update(f"{rel}:{info.st_size}".encode("utf-8"))
            count += 1
            size += info.st_size
    return count, size, digest.hexdigest()


def backup_current_prefs(store, version: BlenderVersion) -> tuple[str, str]:
    """把当前 userpref.blend 备份到快照目录，供恢复/写回前共用。

    返回 (备份路径, 错误信息)。成功时错误信息为空；没有偏好文件时返回 ("", "")。
    备份失败返回非空错误信息，调用方应中止后续危险操作。
    """
    prefs = prefs_state.prefs_file(version)
    if prefs is None or not prefs.exists():
        return "", ""
    try:
        target = snapshot_root(store) / (
            "userpref_before_" + str(time.time_ns()) + ".blend")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(prefs, target)
        # 校验备份完整：大小一致才认为备份成功
        if target.stat().st_size != prefs.stat().st_size:
            return "", "备份文件大小与原文件不一致，已中止"
        return str(target), ""
    except Exception as exc:
        return "", f"备份当前偏好失败：{exc}"


@serialized
def create_snapshot(store, version: BlenderVersion, reason: str = "手动保存",
                    permanent: bool = False,
                    extra_dirs: Iterable[str] = (),
                    preference_diff: dict | None = None,
                    include_addons: bool = False,
                    shared_dirs: Iterable[str] = ()) -> dict[str, Any]:
    """创建一份快照；偏好文件不存在时抛出 FileNotFoundError。

    preference_diff：可选的「与出厂默认不同」差异记录（来自 prefs_values.build_diff）。
    只把差异写进 manifest，完整 userpref.blend 始终保留用于恢复；
    未提供差异时 manifest 标记为 not_collected，不隐式启动 Blender。

    include_addons=True 时额外保存本地插件文件（完整环境快照）：
    记录来源分类、版本、源路径、目标路径与共享状态；共享插件只打包一次。
    """
    prefs = prefs_state.prefs_file(version)
    if prefs is None:
        raise FileNotFoundError("该版本还没有 userpref.blend，请先在 Blender 中保存一次偏好设置")

    extra = list(extra_dirs)
    addons = addon_scan.scan_version(version, extra)
    state = prefs_state.read_enabled(version, [addon.module for addon in addons])
    install_root = Path(version.exe).parent
    addon_rows = []
    risk_items: list[dict] = []
    online_items: list[dict] = []
    builtin_count = 0
    enabled_count = 0
    for addon in addons:
        enabled = bool(state.enabled.get(addon.module)) if state.status == prefs_state.OK else False
        if enabled:
            enabled_count += 1
        inside = _inside_install(addon.path, install_root)
        category = _addon_category(addon, inside)
        if category == "local":
            risk_items.append({"name": addon.name, "module": addon.module, "path": addon.path})
        elif category == "online":
            online_items.append({
                "name": addon.name,
                "module": addon.module,
                "repo": (version.repo_names or {}).get(addon.repo, addon.repo),
            })
        elif category == "builtin":
            builtin_count += 1
        addon_rows.append({
            "name": addon.name,
            "module": addon.module,
            "version": addon.version,
            "kind": addon.kind,
            "enabled": enabled,
            "path": addon.path,
            "inside_install": inside,
            "category": category,
        })

    created = time.time()
    root = snapshot_root(store)
    root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(created))
    archive = root / f"prefs_{_safe(version.version)}_{stamp}.zip"
    index = 1
    while archive.exists():
        archive = root / f"prefs_{_safe(version.version)}_{stamp}_{index}.zip"
        index += 1

    try:
        prefs_mtime = prefs.stat().st_mtime
        prefs_size = prefs.stat().st_size
    except Exception:
        prefs_mtime = created
        prefs_size = 0

    environment: dict[str, Any] = {
        "schema_version": ENV_SCHEMA_VERSION,
        "included": bool(include_addons),
        "items": [],
    }
    if include_addons:
        env_items = collect_environment_items(addons, version, extra, shared_dirs)
        environment.update({
            "items": env_items,
            "addon_count": len(env_items),
            "file_count": 0,
            "size_bytes": 0,
            "shared_dirs": [str(path) for path in _shared_roots(extra, shared_dirs)],
        })

    manifest = {
        "app": "Blender 管家",
        "created_at": created,
        "version": version.version,
        "exe": version.exe,
        "reason": reason,
        "prefs_path": str(prefs),
        "prefs_mtime": prefs_mtime,
        "prefs_size": prefs_size,
        "signature": signature(version, extra),
        "installed_count": len(addons),
        "enabled_count": enabled_count,
        "enabled_known": state.status == prefs_state.OK,
        "risk_count": len(risk_items),
        "risk_addons": [item["name"] for item in risk_items],
        "risk_items": risk_items,
        "online_count": len(online_items),
        "online_items": online_items,
        "builtin_count": builtin_count,
        "addons": addon_rows,
        "environment": environment,
    }
    # 差异记录：只存「与出厂默认不同」的修改项，完整偏好仍在 userpref.blend 中
    if preference_diff and preference_diff.get("changes") is not None:
        diff_payload = {
            "schema_version": 1,
            "status": preference_diff.get("status", "complete"),
            "source": "rna-default",
            "source_signature": manifest["signature"],
            "generated_at": created,
            "changes": preference_diff.get("changes", []),
            "unresolved": preference_diff.get("unresolved", []),
        }
    else:
        diff_payload = {"schema_version": 1, "status": "not_collected",
                        "changes": [], "unresolved": []}
    manifest["preference_diff"] = diff_payload
    diff_counts = (preference_diff or {}).get("counts") or {}
    diff_status = diff_payload["status"]
    change_count = int(diff_counts.get("total", len(diff_payload["changes"])))
    unresolved_count = int(diff_counts.get("unresolved", len(diff_payload["unresolved"])))
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.write(prefs, PREFS_NAME)
        total_files = 0
        total_size = 0
        for item in environment.get("items", []):
            source = Path(str(item.get("source_path") or ""))
            if not source.exists():
                item["missing"] = True
                continue
            try:
                files, size, content_hash = _zip_entry(zf, source, str(item["payload_prefix"]))
                item.update({"file_count": files, "size_bytes": size,
                             "content_hash": content_hash})
                total_files += files
                total_size += size
            except Exception as exc:
                item["error"] = str(exc)
        environment["file_count"] = total_files
        environment["size_bytes"] = total_size
        manifest["environment"] = environment
        # manifest 最后写入，确保带上插件文件统计
        zf.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))

    record = {
        "id": new_id(),
        "created_at": created,
        "version": version.version,
        "exe": version.exe,
        "archive_path": str(archive),
        "size_bytes": archive.stat().st_size,
        "permanent": bool(permanent),
        "reason": reason,
        "source_sig": manifest["signature"],
        "installed_count": manifest["installed_count"],
        "enabled_count": manifest["enabled_count"],
        "enabled_known": manifest["enabled_known"],
        "risk_count": manifest["risk_count"],
        "risk_addons": manifest["risk_addons"],
        "risk_items": manifest["risk_items"],
        "online_count": manifest["online_count"],
        "online_items": manifest["online_items"],
        "builtin_count": manifest["builtin_count"],
        "diff_status": diff_status,
        "change_count": change_count,
        "unresolved_count": unresolved_count,
        "env_included": bool(environment.get("included")),
        "env_addon_count": int(environment.get("addon_count", 0) or 0),
        "env_file_count": int(environment.get("file_count", 0) or 0),
        "env_size_bytes": int(environment.get("size_bytes", 0) or 0),
        "note": "",
    }
    items = load_index(store)
    items.insert(0, record)
    save_index(store, items)
    return record


def _unlink_archive(record: dict[str, Any]) -> None:
    path = Path(str(record.get("archive_path", "")))
    try:
        if path.exists():
            path.unlink()
    except Exception:
        pass


@serialized
def apply_retention(store, keep: int = DEFAULT_KEEP, days: int = RETENTION_DAYS,
                    now: float | None = None) -> dict[str, Any]:
    """按数量与时间清理旧快照，并应用“30 天无变化则永久保存”的保险规则。"""
    items = load_index(store)
    if not items:
        return {"deleted": 0, "permanent": 0, "kept": 0}
    now = time.time() if now is None else float(now)
    keep = max(1, int(keep or DEFAULT_KEEP))
    window = max(1, int(days)) * 86400

    groups: dict[str, list[dict[str, Any]]] = {}
    for record in items:
        key = str(record.get("exe", "")).lower() or str(record.get("version", ""))
        groups.setdefault(key, []).append(record)

    marked = 0
    for group in groups.values():
        newest = max(group, key=lambda item: float(item.get("created_at", 0) or 0))
        if not newest.get("permanent") and now - float(newest.get("created_at", 0) or 0) > window:
            newest["permanent"] = True
            note = str(newest.get("note") or "")
            newest["note"] = (note + "；近 30 天没有设置变化，已永久保存").strip("；")
            marked += 1

    kept: list[dict[str, Any]] = []
    deleted = 0
    for group in groups.values():
        normal = sorted(
            [item for item in group if not item.get("permanent")],
            key=lambda item: float(item.get("created_at", 0) or 0),
            reverse=True,
        )
        drop_ids = set()
        for rank, record in enumerate(normal):
            too_old = now - float(record.get("created_at", 0) or 0) > window
            over_count = rank >= keep
            if too_old or over_count:
                drop_ids.add(str(record.get("id")))
                _unlink_archive(record)
                deleted += 1
        for record in group:
            if str(record.get("id")) not in drop_ids:
                kept.append(record)

    save_index(store, kept)
    return {"deleted": deleted, "permanent": marked,
            "kept": len(kept), "permanent_total": sum(1 for r in kept if r.get("permanent"))}


@serialized
def set_permanent(store, snapshot_id: str, value: bool) -> bool:
    items = load_index(store)
    changed = False
    for record in items:
        if str(record.get("id")) == snapshot_id:
            record["permanent"] = bool(value)
            record["note"] = "用户手动固定，不会自动删除" if value else ""
            changed = True
            break
    if changed:
        save_index(store, items)
    return changed


@serialized
def delete_snapshot(store, snapshot_id: str) -> bool:
    items = load_index(store)
    target = next((item for item in items if str(item.get("id")) == snapshot_id), None)
    if target is None:
        return False
    _unlink_archive(target)
    save_index(store, [item for item in items if str(item.get("id")) != snapshot_id])
    return True


@serialized
def restore_snapshot(store, record: dict[str, Any],
                     version: BlenderVersion) -> tuple[bool, str]:
    """把快照里的 userpref.blend 恢复到该版本（先备份当前偏好）。"""
    from app.core import live_bridge

    if live_bridge.is_running(version):
        return False, "该版本 Blender 正在运行。请先关闭 Blender，再恢复偏好设置。"

    archive = Path(str(record.get("archive_path", "")))
    if not archive.exists():
        return False, "设置快照文件不存在，可能已被手动删除。"

    prefs = prefs_state.prefs_file(version)
    target_dir = prefs.parent if prefs else (Path(version.config_dir) if version.config_dir else None)
    if target_dir is None:
        return False, "缺少该版本的配置目录信息，请先在“Blender 版本”页重新检测。"

    safety_text = "（当前没有 userpref.blend，无需备份）"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        if prefs is not None and prefs.exists():
            safety = snapshot_root(store) / (
                "userpref_before_restore_" +
                time.strftime("%Y%m%d_%H%M%S", time.localtime()) + ".blend")
            safety.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(prefs, safety)
            safety_text = f"当前偏好已备份到：{safety}"
        with zipfile.ZipFile(archive) as zf:
            data = zf.read(PREFS_NAME)
            try:
                manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8", errors="ignore"))
            except Exception:
                manifest = {}
        target = target_dir / PREFS_NAME
        temp = target.with_suffix(".restore.tmp")
        temp.write_bytes(data)
        os.replace(temp, target)
        message = f"已恢复偏好设置：{target}\n\n{safety_text}\n\n请重新启动 Blender 生效。"
        online = manifest.get("online_items") if isinstance(manifest, dict) else None
        if isinstance(online, list) and online:
            names = "、".join(str(item.get("name", "")) for item in online[:20] if item.get("name"))
            message += ("\n\n以下插件来自 Blender 官方在线扩展库，无需备份文件；"
                        "如当前版本未安装，请在 Blender 的“获取扩展”中搜索名称重新安装：\n" + names)
        risk = manifest.get("risk_items") if isinstance(manifest, dict) else None
        if isinstance(risk, list) and risk:
            message += "\n\n提醒：该设置快照还记录了需要备份的本地插件文件；如果它们已被删除，请从备份包恢复。"
        return True, message
    except Exception as exc:
        return False, f"恢复失败：{exc}"


def _zip_members(zf: zipfile.ZipFile, prefix: str) -> dict[str, zipfile.ZipInfo]:
    base = prefix.rstrip("/") + "/"
    members: dict[str, zipfile.ZipInfo] = {}
    for info in zf.infolist():
        name = info.filename.replace("\\", "/")
        if info.is_dir() or not name.startswith(base):
            continue
        members[name[len(base):]] = info
    return members


def _member_fingerprint(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> tuple[int, str]:
    size = int(info.file_size or 0)
    if size > SIGNATURE_MAX_HASH_BYTES:
        return size, ""
    digest = hashlib.sha1()
    try:
        with zf.open(info) as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        return size, digest.hexdigest()
    except Exception:
        return size, ""


def _target_fingerprints(target: Path) -> dict[str, tuple[int, str]]:
    result: dict[str, tuple[int, str]] = {}
    try:
        if target.is_file():
            info = target.stat()
            digest = _file_hash(target) if info.st_size <= SIGNATURE_MAX_HASH_BYTES else ""
            return {target.name: (info.st_size, digest)}
        if not target.is_dir():
            return result
        for current, dirs, files in os.walk(target):
            dirs[:] = sorted((name for name in dirs if name not in SIGNATURE_SKIP_PARTS),
                             key=str.lower)
            for name in sorted(files, key=str.lower):
                if name in SIGNATURE_SKIP_PARTS:
                    continue
                file = Path(current) / name
                try:
                    info = file.stat()
                except Exception:
                    continue
                rel = file.relative_to(target).as_posix()
                digest = _file_hash(file) if info.st_size <= SIGNATURE_MAX_HASH_BYTES else ""
                result[rel] = (info.st_size, digest)
    except Exception:
        pass
    return result


def _environment_diff(zf: zipfile.ZipFile,
                      item: dict[str, Any]) -> tuple[bool, dict[str, list[str]]]:
    """比较快照内插件文件与目标位置，返回 (是否一致, 差异清单)。"""
    members = _zip_members(zf, str(item.get("payload_prefix") or ""))
    expected = {rel: _member_fingerprint(zf, info) for rel, info in members.items()}
    target = Path(str(item.get("target_path") or ""))
    current = _target_fingerprints(target)
    missing = sorted(set(expected) - set(current))
    extra = sorted(set(current) - set(expected))
    changed = sorted(
        rel for rel in set(expected) & set(current)
        if expected[rel][0] != current[rel][0]
        or (expected[rel][1] and current[rel][1] and expected[rel][1] != current[rel][1])
    )
    return (not missing and not extra and not changed,
            {"missing": missing, "extra": extra, "changed": changed})


def _extract_members(zf: zipfile.ZipFile, prefix: str, dest: Path) -> None:
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    for rel, info in _zip_members(zf, prefix).items():
        target = (dest / rel).resolve()
        if dest not in target.parents and target != dest:
            raise ValueError("快照包含越界路径，已阻止解压")
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as source, open(target, "wb") as handle:
            shutil.copyfileobj(source, handle)


def _shared_in_use(store, version: BlenderVersion, module: str,
                   target: Path) -> tuple[bool, str]:
    """判断共享插件是否被其它登记的 Blender 版本使用。"""
    for other in store.versions:
        if str(other.exe).lower() == str(version.exe).lower():
            continue
        try:
            state = prefs_state.read_enabled(other, [module])
        except Exception:
            return True, f"Blender {other.version}（状态无法确认）"
        if state.status == prefs_state.OK:
            if state.enabled.get(module):
                return True, f"Blender {other.version}"
        else:
            # 无法确认时保守处理：不删除/覆盖共享插件
            return True, f"Blender {other.version}（状态无法确认）"
    return False, ""


@serialized
def restore_environment(store, record: dict[str, Any], version: BlenderVersion,
                        backup_dir: str = "",
                        add_record: Callable[[Any], None] | None = None,
                        dry_run: bool = False) -> dict[str, Any]:
    """恢复完整环境快照中的插件文件。

    流程：差异比较 → 删除/覆盖前自动备份 → 写入 → 失败按插件回滚。
    共享插件若被其它 Blender 版本使用，则只跳过、不删除、不覆盖。
    """
    from app.core import backup as backup_core

    result: dict[str, Any] = {
        "ok": False, "message": "", "dry_run": bool(dry_run),
        "restored": [], "skipped": [], "failed": [], "planned": [],
        "backups": [],
    }
    archive = Path(str(record.get("archive_path") or ""))
    if not archive.is_file():
        result["message"] = "设置快照文件不存在，可能已被手动删除。"
        return result
    try:
        with zipfile.ZipFile(archive) as zf:
            try:
                manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8", errors="ignore"))
            except Exception:
                manifest = {}
            environment = (manifest or {}).get("environment") or {}
            if not environment.get("included"):
                result["message"] = "这份设置快照没有包含插件文件，只能恢复偏好设置。"
                return result
            items = [item for item in (environment.get("items") or []) if isinstance(item, dict)]
            for item in items:
                module = str(item.get("module") or "")
                target = Path(str(item.get("target_path") or ""))
                if item.get("missing") or item.get("error"):
                    result["failed"].append({"module": module, "error": "快照未完整保存该插件"})
                    continue
                if not module or not target.is_absolute() or not target.name:
                    result["failed"].append({"module": module, "error": "快照条目缺少目标路径"})
                    continue
                try:
                    same, diff = _environment_diff(zf, item)
                except Exception as exc:
                    result["failed"].append({"module": module, "error": f"差异比较失败：{exc}"})
                    continue
                if same:
                    result["skipped"].append({"module": module, "reason": "文件已一致"})
                    continue
                if item.get("shared"):
                    in_use, who = _shared_in_use(store, version, module, target)
                    if in_use:
                        result["skipped"].append({
                            "module": module,
                            "reason": f"共享插件正被 {who} 使用，未删除/覆盖",
                        })
                        continue
                if dry_run:
                    result["planned"].append({
                        "module": module, "target": str(target),
                        "changed": diff.get("changed", []),
                        "missing": diff.get("missing", []),
                        "extra": diff.get("extra", []),
                    })
                    continue

                def protect(path):
                    from app.core.addon_scan import preview_addon
                    old = preview_addon(path)
                    safety = backup_core.backup_path(path, module, str(item.get("name") or module),
                        old.version if old else "未知", item.get("kind") or "legacy", version.version,
                        backup_dir, note="恢复完整环境前自动备份")
                    if add_record:
                        add_record(safety)
                    result["backups"].append(safety.to_dict())
                try:
                    with tempfile.TemporaryDirectory(prefix="bm_env_") as tmp:
                        _extract_members(zf, str(item["payload_prefix"]), Path(tmp))
                        src = Path(tmp) if item.get("is_dir", True) else Path(tmp) / target.name
                        replace_item(src, target, True, protect)
                    result["restored"].append({"module": module, "target": str(target)})
                except Exception as exc:
                    entry = {"module": module, "error": str(exc)}
                    result["failed"].append(entry)
    except Exception as exc:
        result["message"] = f"读取设置快照失败：{exc}"
        return result

    result["ok"] = not result["failed"]
    if dry_run:
        result["message"] = (
            f"差异比较完成：需恢复 {len(result['planned'])} 个，"
            f"已一致 {len(result['skipped'])} 个，失败 {len(result['failed'])} 个。")
    else:
        result["message"] = (
            f"环境恢复完成：成功 {len(result['restored'])} 个，"
            f"跳过 {len(result['skipped'])} 个，失败 {len(result['failed'])} 个。")
    if result["failed"]:
        result["message"] += " 详情：" + "；".join(
            f"{item.get('module')}: {item.get('error')}" for item in result["failed"][:6])
    return result


DUMP_SCRIPT = r'''
import bpy, json, os, sys


def simple(value):
    if value is None or isinstance(value, (bool, int, float)):
        return True
    return isinstance(value, str) and len(value) <= 2000


def collect(obj, limit=200):
    data = {}
    try:
        names = [name for name in dir(obj) if not name.startswith("_")]
    except Exception:
        return data
    for name in names[:limit]:
        try:
            value = getattr(obj, name)
        except Exception:
            continue
        if callable(value):
            continue
        try:
            if simple(value):
                data[name] = value
            elif (isinstance(value, (list, tuple)) and len(value) <= 30
                  and all(simple(item) for item in value)):
                data[name] = list(value)
        except Exception:
            continue
    return data


data = {
    "系统信息": {},
    "界面偏好": {},
    "编辑偏好": {},
    "文件路径": {},
    "输入与操作": {},
    "已启用插件": [],
    "插件设置": {},
}
try:
    prefs = bpy.context.preferences
    print("BM_STAGE=45|正在读取系统偏好", flush=True)
    data["系统信息"] = {
        "Blender 版本": bpy.app.version_string,
        "Python 版本": sys.version.split()[0],
        "二进制路径": bpy.app.binary_path,
        "配置目录": bpy.utils.user_resource("CONFIG"),
    }
    data["界面偏好"] = collect(prefs.view)
    data["编辑偏好"] = collect(prefs.edit)
    data["文件路径"] = collect(prefs.filepaths)
    data["输入与操作"] = collect(prefs.inputs)
    print("BM_STAGE=60|正在读取已启用插件清单", flush=True)
    try:
        modules = sorted(prefs.addons.keys())
    except Exception:
        modules = []
    data["已启用插件"] = modules
    settings = {}
    total = max(1, len(modules))
    for index, module in enumerate(modules):
        try:
            values = collect(prefs.addons[module].preferences, limit=120)
        except Exception:
            values = {}
        if values:
            settings[module] = values
        if index % 3 == 0 or index == total - 1:
            percent = 62 + int(32 * (index + 1) / total)
            print("BM_STAGE=%d|正在读取插件设置 %d/%d" % (percent, index + 1, len(modules)),
                  flush=True)
    data["插件设置"] = settings
except Exception as exc:
    data["读取错误"] = str(exc)

out = ""
if "--" in sys.argv:
    index = sys.argv.index("--")
    if len(sys.argv) > index + 1:
        out = sys.argv[index + 1]
print("BM_STAGE=95|正在写入设置参数文件", flush=True)
with open(out, "w", encoding="utf-8") as handle:
    json.dump(data, handle, ensure_ascii=False, indent=1, default=str)
print("BM_STAGE=99|即将完成", flush=True)
print("BM_PREFS_OK=" + out, flush=True)
'''


def dump_preferences(exe: str, timeout: float = 150, progress=None) -> dict[str, Any]:
    """后台启动一次 Blender，导出可读的偏好参数与插件设置（只读，不改文件）。

    progress(百分比, 阶段说明) 会随 Blender 输出的阶段标记实时回调；
    在 Blender 启动、加载插件期间没有输出，界面应显示“已用时”作为活动提示。
    """
    def report(percent: int, label: str) -> None:
        if progress is None:
            return
        try:
            progress(max(0, min(100, int(percent))), str(label))
        except Exception:
            pass

    temp_dir = Path(tempfile.mkdtemp(prefix="bm_prefs_"))
    script = temp_dir / "dump_prefs.py"
    output = temp_dir / "prefs.json"
    try:
        script.write_text(DUMP_SCRIPT, "utf-8")
        report(3, "正在启动后台 Blender（加载已启用插件）")

        def on_line(line: str) -> bool | None:
            if line.startswith("BM_PREFS_OK="):
                # 数据已写完，立即结束后台 Blender，避免等待其缓慢退出
                report(100, "读取完成")
                return True
            if not line.startswith("BM_STAGE="):
                return None
            percent_text, _, label = line[len("BM_STAGE="):].partition("|")
            try:
                percent = int(percent_text)
            except ValueError:
                percent = 0
            report(percent, label or "正在读取设置参数")
            return None

        result = run_capture_progress(
            [exe, "--background", "--python", str(script), "--", str(output)],
            timeout=timeout, on_line=on_line, cwd=str(Path(exe).parent))
        if not output.exists():
            if result.timed_out:
                raise RuntimeError(
                    f"读取超时（{timeout:.0f} 秒）。已启用插件较多时后台加载会很慢，"
                    "可稍后重试；若反复超时，可到“偏好设置 → 保存历史”查看已保存的设置快照。")
            tail = (result.output or "").strip()[-600:]
            raise RuntimeError("Blender 没有返回偏好数据。" + ("\n\n" + tail if tail else ""))
        data = json.loads(output.read_text("utf-8"))
        data["_meta"] = {"ok": True, "duration": round(result.duration, 1),
                         "timed_out": result.timed_out}
        report(100, "读取完成")
        return data
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
