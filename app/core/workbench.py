"""按安装路径隔离的工作方案、原位回收、版本回退与检查。"""
from __future__ import annotations

import shutil
import time
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from app.core import addon_scan, addon_state, addon_toggle, backup, compat, live_bridge, prefs_backup
from app.core.file_ops import target_path, replace_item, serialized
from app.models import new_id


def _save(store, key, value):
    with store._lock:
        previous = store.data.get(key)
        store.data[key] = value
        try:
            store.save()
        except Exception:
            if previous is None:
                del store.data[key]
            else:
                store.data[key] = previous
            raise


def writable_roots(version, extra):
    roots = {p.resolve() for p, ro in addon_scan._legacy_roots(version, extra) if not ro}
    roots.update(p.resolve() for _, _, p, ro in addon_scan._extension_roots(version) if not ro)
    return roots


def trash_paths(row):
    src = Path(row["origin"])
    uid = row["id"]
    if not src.is_absolute() or not re.fullmatch("[a-fA-F0-9-]{32,36}", uid):
        raise ValueError("回收记录无效")
    src = target_path(src.parent, src.name)
    box = target_path(src.parent, ".bm_recycle")
    folder = target_path(box, uid)
    return src, target_path(folder, src.name)


@serialized
def recycle(store, version, addon, extra):
    row = dict(id=new_id(), name=addon.name, origin=str(Path(addon.path).absolute()),
               exe=version.exe, blender=version.version, version=addon.version, time=time.time())
    src, dest = trash_paths(row)
    if addon.readonly or src.parent not in writable_roots(version, extra):
        raise ValueError("仅允许回收所选版本可写目录内的插件")
    current = addon_scan.preview_addon(src)
    if not current or current.fingerprint != addon.fingerprint:
        raise ValueError("插件已变化，请重新扫描")
    dest.parent.mkdir(parents=True, exist_ok=False)
    prior = store.data.get("trash", [])
    try:
        _save(store, "trash", [row, *prior])
        try:
            src.rename(dest)
        except Exception:
            _save(store, "trash", prior)
            raise
    finally:
        if not dest.exists():
            dest.parent.rmdir()
    return row


@serialized
def take_out(store, row, permanent=False):
    rows = store.data.get("trash", [])
    if row not in rows:
        raise ValueError("回收记录已变更，请刷新")
    src, dest = trash_paths(row)
    if not dest.exists():
        raise FileNotFoundError(f"找不到回收文件，请检查磁盘连接\n{dest}")
    if permanent:
        if dest.is_dir():
            shutil.rmtree(dest)
        else:
            dest.unlink()
    else:
        if src.exists():
            raise FileExistsError("原位置已有同名项目，未覆盖。请先处理现有文件。")
        dest.rename(src)
    try:
        _save(store, "trash", [r for r in rows if r["id"] != row["id"]])
    except Exception:
        if not permanent:
            src.rename(dest)
        raise
    for folder in [dest.parent, dest.parent.parent]:
        try:
            folder.rmdir()
        except OSError:
            pass
    return "已永久删除回收项" if permanent else f"已还原至 {src}"


def profiles(store, version):
    return store.data.get("profiles", {}).get(version.exe.lower(), {})


@serialized
def save_profile(store, version, name, choices):
    name = name.strip()
    if not name or len(name) > 48:
        raise ValueError("方案名需要 1 到 48 个字符。")
    group = dict(profiles(store, version))
    if choices is None:
        group.pop(name, None)
    elif not choices:
        raise ValueError("至少为一个插件指定启用或禁用。")
    else:
        group[name] = dict(choices)
    _save(store, "profiles", {**store.data.get("profiles", {}), version.exe.lower(): group})


def scan(store, version, extra):
    all_items = addon_scan.scan_version(version, extra, duplicates=True)
    by_name = defaultdict(dict)
    notes = []
    for a in all_items:
        by_name[a.module.casefold()][Path(a.path).resolve()] = a
        status, detail = compat.static_compat(a, version)
        if status in ("不兼容", "机制不支持"):
            notes.append((status, a.name, detail))
        if a.extra.get("manifest_error"):
            notes.append(("清单异常", a.name, a.extra["manifest_error"]))
    usable = []
    for group in by_name.values():
        if len(group) > 1:
            for a in group.values():
                notes.append(("重复模块", a.module, a.path))
        else:
            usable.extend(group.values())
    state = addon_state.read_state(version, [a.module for a in usable])
    latest = {}
    for t in store.tests_for_version(version.version):
        if t.exe.lower() == version.exe.lower():
            latest.setdefault(t.module, t)
    ranking = []
    for a in usable:
        t = latest.get(a.module)
        if t and t.fingerprint and t.fingerprint == a.fingerprint and not t.stale and t.duration_ms:
            ranking.append((t.duration_ms, a.name, t.status_label, a.module))
    return [a for a in usable if not a.readonly], state, notes, sorted(ranking, reverse=True)


def changes(items, state, choices):
    pending, skipped = [], set(choices)
    for a in items:
        old = state.is_enabled(a.module)
        if a.module in choices and old is not None and not a.readonly:
            skipped.discard(a.module)
            if choices[a.module] != old:
                pending.append((a, choices[a.module]))
    return pending, skipped


@serialized
def apply_profile(store, version, extra, pending):
    if not pending:
        return "当前状态已匹配。"
    if live_bridge.is_running(version):
        raise ValueError("请保存偏好并关闭该版本 Blender 后再切换方案。")
    items, state, _, _ = scan(store, version, extra)
    actual, skipped = changes(items, state, {a.module: value for a, value in pending})
    expected = {(a.module, a.path, a.fingerprint, value) for a, value in pending}
    if skipped or expected != {(a.module, a.path, a.fingerprint, value) for a, value in actual}:
        raise ValueError("扫描后插件或启用状态发生变化，请刷新方案。")
    snap = prefs_backup.create_snapshot(store, version, "方案切换前", permanent=True, extra_dirs=extra)
    settings = store.settings
    try:
        for value in (False, True):
            group = [a for a, wanted in actual if wanted == value]
            if not group:
                continue
            if addon_toggle.plan(version)["mode"] != addon_toggle.MODE_BACKGROUND:
                raise ValueError("Blender 正在运行，已中止")
            _, results = addon_toggle.toggle(version, group, value,
                max(180, float(settings.get("test_timeout", 120)) * 2), settings["log_dir"],
                addon_toggle.MODE_BACKGROUND)
            errors = [a.name + "  " + str(r.get("message", "")) for a, r in results if not r.get("ok")]
            if errors or len(results) != len(group):
                raise RuntimeError("\n".join(errors[:8]) or "部分操作没有返回结果")
        state = addon_state.read_state(version, [a.module for a, _ in actual], use_live=False)
        if any(state.is_enabled(a.module) != value for a, value in actual):
            raise ValueError("复核已保存的插件状态未通过")
    except Exception as exc:
        ok, message = prefs_backup.restore_snapshot(store, snap, version)
        raise RuntimeError(f"方案未完成 · {exc}\n偏好回滚{'成功' if ok else '失败'}\n{message}\n快照 {snap['archive_path']}") from exc
    return f"已切换 {len(actual)} 个插件。原偏好保存在设置快照中。"


@serialized
def rollback(store, version, extra, record):
    if live_bridge.is_running(version):
        raise ValueError("请先关闭该版本 Blender")
    src = Path(record.source_path)
    if not src.is_absolute() or src.parent.resolve() not in writable_roots(version, extra):
        raise ValueError("原路径不在当前版本的插件目录。可通过备份与迁移页恢复到默认目录。")
    def protect(path):
        old = addon_scan.preview_addon(path)
        if not old:
            raise ValueError("当前位置不是可识别的插件")
        store.add_backup(backup.backup_addon(old, version, store.settings["backup_dir"], "版本回退前"))
    with TemporaryDirectory() as temp:
        payload = backup.unpack(Path(record.archive_path), Path(temp), record.kind)
        if payload.name.lower() != src.name.lower():
            raise ValueError("归档内名称和原路径不一致")
        replace_item(payload, src, True, protect)
    return f"已还原 {record.addon_name} · {record.addon_version}\n{src}"


def factory_start(version):
    subprocess.Popen([version.exe, "--factory-startup", "--disable-autoexec"], cwd=str(Path(version.exe).parent))
