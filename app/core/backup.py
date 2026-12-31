"""插件备份、恢复与跨版本迁移。

备份包结构（ZIP）：
    bm_backup.json          # 元信息
    payload/<插件目录或文件>  # 原始内容
"""
from __future__ import annotations

import json
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from app.core.file_ops import replace_item, same_path, target_path, write_lock
from app.models import AddonInfo, BackupRecord, BlenderVersion, new_id

IGNORE_PARTS = {"__pycache__", ".git", "__MACOSX"}


def _timestamp() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def _safe(text: str) -> str:
    keep = []
    for ch in str(text):
        if ch.isalnum() or ch in "._-":
            keep.append(ch)
        else:
            keep.append("_")
    return ("".join(keep).strip("_") or "plugin")[:60]


def _zip_tree(zf: zipfile.ZipFile, base: Path, prefix: str) -> tuple[int, int]:
    count = 0
    size = 0
    if base.is_file():
        zf.write(base, prefix)
        return 1, base.stat().st_size
    for file in base.rglob("*"):
        if any(part in IGNORE_PARTS for part in file.relative_to(base).parts):
            continue
        if not file.is_file():
            continue
        arc = prefix + "/" + file.relative_to(base).as_posix()
        zf.write(file, arc)
        count += 1
        size += file.stat().st_size
    return count, size


def backup_addon(addon: AddonInfo, version: BlenderVersion, backup_dir: str,
                 note: str = "") -> BackupRecord:
    return backup_path(addon.path, addon.module, addon.name, addon.version, addon.kind,
                       version.version, backup_dir, note=note)


def backup_path(source_path: str | Path, module: str, name: str, version_text: str, kind: str,
                blender_version: str, backup_dir: str, note: str = "") -> BackupRecord:
    src = Path(source_path)
    if not src.exists():
        raise FileNotFoundError(f"要备份的路径不存在：{src}")
    out_dir = Path(backup_dir)
    if src.is_dir() and out_dir.resolve().is_relative_to(src.resolve()):
        raise ValueError("备份位置不能在被备份的插件中")
    out_dir.mkdir(parents=True, exist_ok=True)
    archive = out_dir / f"{_safe(module)}_{_safe(version_text)}_{_timestamp()}.zip"
    index = 1
    while archive.exists():
        archive = out_dir / f"{_safe(module)}_{_safe(version_text)}_{_timestamp()}_{index}.zip"
        index += 1
    created = time.time()
    record = BackupRecord(
        id=new_id(), archive_path=str(archive), module=module, addon_name=name,
        addon_version=version_text, kind=kind, blender_version=blender_version,
        source_path=str(src), created_at=created, note=note,
    )
    payload_prefix = "payload/" + src.name
    meta = {
        "app": "Blender 管家 V1", "created_at": created, "module": module, "name": name,
        "version": version_text, "kind": kind, "blender_version": blender_version,
        "source_path": str(src), "payload_prefix": payload_prefix, "note": note,
    }
    with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("bm_backup.json", json.dumps(meta, ensure_ascii=False, indent=2))
        count, size = _zip_tree(zf, src, payload_prefix)
    verify_archive(archive)
    record.size_bytes = archive.stat().st_size
    record.extra = {"payload_prefix": payload_prefix, "file_count": count, "raw_size": size}
    return record


def _read_meta(archive: Path) -> dict[str, Any]:
    with zipfile.ZipFile(archive) as zf:
        try:
            return json.loads(zf.read("bm_backup.json").decode("utf-8", errors="ignore"))
        except Exception:
            return {}


def _extract_payload(archive: Path, dest: Path) -> None:
    dest = dest.resolve()
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if name.endswith("/") or not name.startswith("payload/"):
                continue
            rel = name[len("payload/"):]
            target = (dest / rel).resolve()
            if dest not in target.parents and target != dest:
                raise ValueError("备份包包含越界路径")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as fh:
                shutil.copyfileobj(src, fh)


def verify_archive(archive: str | Path) -> dict[str, Any]:
    """校验备份 ZIP 是否完整可用。

    只有校验通过的备份才允许删除/覆盖目标插件，避免“备份实际已损坏，
    却先把原插件删掉”的情况。
    """
    path = Path(archive)
    if not path.exists():
        raise FileNotFoundError(f"备份文件不存在：{path}")
    if not path.is_file() or path.stat().st_size <= 0:
        raise ValueError("备份文件为空或不是普通文件")
    try:
        with zipfile.ZipFile(path) as zf:
            bad = zf.testzip()
            if bad:
                raise ValueError(f"备份包内文件损坏：{bad}")
            names = [name.replace("\\", "/") for name in zf.namelist()]
            if "bm_backup.json" not in names:
                raise ValueError("备份包缺少 bm_backup.json 元信息")
            payload = [name for name in names
                       if name.startswith("payload/") and not name.endswith("/")]
            if not payload:
                raise ValueError("备份包内没有任何插件文件")
            try:
                meta = json.loads(zf.read("bm_backup.json").decode("utf-8", errors="ignore"))
            except Exception:
                meta = {}
    except zipfile.BadZipFile as exc:
        raise ValueError(f"备份文件不是有效的 ZIP：{exc}") from exc
    return {"meta": meta if isinstance(meta, dict) else {}, "file_count": len(payload)}


def _payload_root(temp: Path) -> Path:
    """从解压后的临时目录里找到插件根（目录或单个文件）。"""
    candidates = list(temp.iterdir())
    if len(candidates) == 1:
        return candidates[0]
    raise ValueError("备份包内未找到唯一的插件根目录")


def _remove_path(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()


def unpack(archive, temp, kind=""):
    """兼容 1.0 的 payload/demo.py/demo.py。目录型插件保持原结构。"""
    info = verify_archive(archive)
    _extract_payload(archive, temp)
    obj = _payload_root(temp)
    if kind == "module" or info["meta"].get("kind") == "module" or obj.suffix.lower() == ".py":
        if obj.is_dir():
            obj = _payload_root(obj)
        if not obj.is_file() or obj.suffix.lower() != ".py":
            raise ValueError("备份未包含单个 Python 文件")
    elif not obj.is_dir():
        raise ValueError("未找到插件文件夹")
    return obj


def _restore_archive_to(archive: Path, dest: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="bm_rollback_") as temp:
        item = unpack(archive, Path(temp))
        if item.name.lower() != dest.name.lower():
            raise ValueError("回滚内容名称与原位置不匹配")
        replace_item(item, dest, True, lambda _: None)


def restore_backup(record: BackupRecord, target_version: BlenderVersion, backup_dir: str,
                   add_record: Callable[[BackupRecord], None] | None = None) -> dict[str, Any]:
    from app.core.installer import install_root
    output = dict(ok=False, message="", target="", safety_backup=None, verified=False,
                  rolled_back=False, rollback_ok=False, phase="start")
    try:
        with tempfile.TemporaryDirectory(prefix="bm_restore_") as temp:
            item = unpack(Path(record.archive_path), Path(temp), record.kind)
            output["verified"] = True
            dest = target_path(install_root(target_version, record.kind, "auto"), item.name)
            output["target"] = str(dest)

            def protect(path):
                from app.core.addon_scan import preview_addon
                old = preview_addon(path)
                safety = backup_path(path, record.module, record.addon_name, old.version if old else '未知',
                                     record.kind, target_version.version, backup_dir, note="恢复前自动备份")
                output["safety_backup"] = safety.to_dict()
                if add_record:
                    add_record(safety)

            replace_item(item, dest, True, protect)
            output.update(ok=True, message=f"已恢复到 {dest}", phase="done")
    except Exception as exc:
        output.update(message=f"恢复失败：{exc}", phase="failed")
    return output


@dataclass
class MigrationItem:
    addon: AddonInfo
    target_kind: str
    target_path: str = ""
    ok: bool = False
    message: str = ""
    backup_record: BackupRecord | None = None
    status: str = "pending"


def plan_migration(source: BlenderVersion, target: BlenderVersion,
                   addons: Iterable[AddonInfo]) -> list[MigrationItem]:
    from app.core.installer import install_root

    items: list[MigrationItem] = []
    for addon in addons:
        item = MigrationItem(addon=addon, target_kind=addon.kind)
        try:
            if addon.readonly:
                raise ValueError("内置或只读插件不参与迁移")
            if addon.kind == "extension" and target.major_minor < (4, 2):
                item.status = "blocked"
                item.message = f"Blender {target.version} 不支持 Extensions"
            else:
                root = install_root(target, addon.kind, "auto")
                name = Path(addon.path).name
                dest = target_path(root, name)
                if same_path(addon.path, dest):
                    raise ValueError("已共用同一插件，跳过")
                item.target_path = str(dest)
        except Exception as exc:
            item.status = "blocked"
            item.message = str(exc)
        items.append(item)
    return items


def migrate(source: BlenderVersion, target: BlenderVersion, addons: Iterable[AddonInfo],
            backup_dir: str, add_record: Callable[[BackupRecord], None] | None = None,
            log_dir: str = "") -> dict[str, Any]:
    """把选中的插件从源版本复制到目标版本；不移动源文件。

    每个插件迁移前，若目标位置已有同名插件，会先备份；失败会尝试回滚该插件。
    """
    results: list[dict[str, Any]] = []
    created: list[BackupRecord] = []
    log_lines = [f"迁移：Blender {source.version} -> Blender {target.version}",
                 f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}"]
    for addon in addons:
        entry = {"module": addon.module, "name": addon.name, "ok": False, "message": "",
                 "target": "", "backup_id": ""}
        try:
            if addon.kind == "extension" and target.major_minor < (4, 2):
                raise ValueError(f"Blender {target.version} 没有 Extensions 系统")
            from app.core.installer import install_root
            root = install_root(target, addon.kind, "auto")
            src = Path(addon.path)
            dest = target_path(root, src.name)
            entry["target"] = str(dest)
            if addon.readonly or same_path(src, dest):
                raise ValueError("只读插件或已共用同一路径，已跳过")

            def protect(path):
                from app.core.addon_scan import preview_addon
                old = preview_addon(path)
                safety = backup_path(path, addon.module, addon.name, old.version if old else '未知', addon.kind,
                                     target.version, backup_dir, note="迁移前自动备份目标插件")
                created.append(safety)
                entry["backup_id"] = safety.id
                if add_record:
                    add_record(safety)

            replace_item(src, dest, True, protect)
            entry.update(ok=True, message="迁移成功")
            log_lines.append(f"[成功] {addon.name} -> {dest}")
        except Exception as exc:
            entry["message"] = f"迁移失败：{exc}"
            log_lines.append(f"[失败] {addon.name}: {exc}")
        results.append(entry)
    log_path = ""
    if log_dir:
        try:
            base = Path(log_dir)
            base.mkdir(parents=True, exist_ok=True)
            path = base / f"migrate_{_timestamp()}.log"
            path.write_text("\n".join(log_lines), "utf-8")
            log_path = str(path)
        except Exception:
            pass
    return {
        "results": results,
        "success": sum(1 for r in results if r["ok"]),
        "failed": sum(1 for r in results if not r["ok"]),
        "backups": [r.to_dict() for r in created],
        "log_path": log_path,
    }
