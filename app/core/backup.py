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
        zf.write(base, prefix + "/" + base.name)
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
    payload_prefix = "payload/" + _safe(src.name)
    if src.is_dir():
        payload_prefix = "payload/" + src.name
    meta = {
        "app": "Blender 管家 V1", "created_at": created, "module": module, "name": name,
        "version": version_text, "kind": kind, "blender_version": blender_version,
        "source_path": str(src), "payload_prefix": payload_prefix, "note": note,
    }
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("bm_backup.json", json.dumps(meta, ensure_ascii=False, indent=2))
        count, size = _zip_tree(zf, src, payload_prefix)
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


def _restore_archive_to(archive: Path, dest: Path) -> None:
    """把备份包内容写回 dest（用于失败回滚），失败时抛出异常。"""
    temp = Path(tempfile.mkdtemp(prefix="bm_rollback_"))
    try:
        _extract_payload(archive, temp)
        extracted = _payload_root(temp)
        _remove_path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if extracted.is_dir():
            shutil.copytree(extracted, dest)
        else:
            shutil.copy2(extracted, dest)
        if not dest.exists():
            raise ValueError("回滚后目标位置仍不存在")
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def restore_backup(record: BackupRecord, target_version: BlenderVersion, backup_dir: str,
                   add_record: Callable[[BackupRecord], None] | None = None) -> dict[str, Any]:
    """把备份恢复到指定 Blender 版本，替换前自动再做一次安全备份。

    安全流程：
    1. 先完整校验来源备份（ZIP、元信息、payload）；
    2. 目标已存在插件时，创建安全备份并**立即**保存备份记录，再校验该备份；
    3. 删除目标、写入新插件；
    4. 写入失败时用安全备份回滚，并明确返回回滚成功/失败。
    """
    from app.core.installer import install_root

    output: dict[str, Any] = {
        "ok": False, "message": "", "target": "", "safety_backup": None,
        "verified": False, "rolled_back": False, "rollback_ok": False,
        "phase": "start",
    }
    archive = Path(record.archive_path)
    dest = Path()

    try:
        info = verify_archive(archive)
        output["verified"] = True
    except Exception as exc:
        output["message"] = f"备份包校验失败：{exc}"
        return output

    meta = info.get("meta") or {}
    payload_prefix = str(meta.get("payload_prefix") or record.extra.get("payload_prefix") or "payload")
    payload_name = Path(payload_prefix).name or record.module
    kind = record.kind or "legacy"

    temp = Path(tempfile.mkdtemp(prefix="bm_restore_"))
    safety_record: BackupRecord | None = None
    dest_removed = False
    try:
        output["phase"] = "extract"
        _extract_payload(archive, temp)
        try:
            extracted = temp / payload_name
            if not extracted.exists():
                extracted = _payload_root(temp)
        except Exception as exc:
            raise ValueError(f"备份包内未找到插件内容：{exc}") from exc

        root = install_root(target_version, kind, "auto")
        dest = root / payload_name
        output["target"] = str(dest)

        if dest.exists():
            output["phase"] = "safety_backup"
            safety_record = backup_path(
                dest, record.module, record.addon_name, record.addon_version,
                kind, target_version.version, backup_dir, note="恢复前自动备份")
            # 立即保存备份记录，避免随后写盘失败时记录丢失
            if add_record:
                add_record(safety_record)
            output["safety_backup"] = safety_record.to_dict()
            # 删除目标前先确认安全备份真的可用
            verify_archive(safety_record.archive_path)

        output["phase"] = "replace"
        if dest.exists():
            # 先标记已开始删除：即使 rmtree 中途失败，也要进入回滚分支
            dest_removed = True
            _remove_path(dest)
        if extracted.is_dir():
            shutil.copytree(extracted, dest)
        else:
            shutil.copy2(extracted, dest)
        if not dest.exists():
            raise ValueError("写入后目标位置不存在")

        output.update({
            "ok": True,
            "target": str(dest),
            "message": f"已恢复到 {dest}",
            "phase": "done",
        })
        return output
    except Exception as exc:
        output["message"] = f"恢复失败：{exc}"
        output["phase"] = "failed"
        if safety_record is not None and dest_removed:
            output["rolled_back"] = True
            try:
                _restore_archive_to(Path(safety_record.archive_path), dest)
                output["rollback_ok"] = True
                output["phase"] = "rolled_back"
                output["message"] += "；已用恢复前安全备份回滚，原插件已恢复"
            except Exception as rollback_exc:
                output["rollback_ok"] = False
                output["phase"] = "rollback_failed"
                output["message"] += (
                    f"；回滚失败：{rollback_exc}。原插件可能已丢失，"
                    f"请手动从安全备份恢复：{safety_record.archive_path}")
        elif not safety_record:
            # 目标原本不存在，清理可能写入一半的新内容，避免留下损坏目录
            try:
                _remove_path(dest)
            except Exception:
                pass
            output["message"] += "；目标位置原本没有插件，已清理未完成的写入"
        return output
    finally:
        shutil.rmtree(temp, ignore_errors=True)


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
            if addon.kind == "extension" and target.major_minor < (4, 2):
                item.status = "blocked"
                item.message = f"Blender {target.version} 不支持 Extensions"
            else:
                root = install_root(target, addon.kind, "auto")
                name = Path(addon.path).name
                item.target_path = str(root / name)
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
            dest = root / src.name
            entry["target"] = str(dest)
            safety = None
            if dest.exists():
                safety = backup_path(dest, addon.module, addon.name, addon.version, addon.kind,
                                     target.version, backup_dir, note="迁移前自动备份目标插件")
                created.append(safety)
                entry["backup_id"] = safety.id
                if add_record:
                    add_record(safety)
                shutil.rmtree(dest) if dest.is_dir() else dest.unlink()
            if src.is_dir():
                shutil.copytree(src, dest)
            else:
                shutil.copy2(src, dest)
            if not dest.exists():
                raise ValueError("复制后目标文件不存在")
            entry["ok"] = True
            entry["message"] = "迁移成功"
            log_lines.append(f"[成功] {addon.name} -> {dest}")
        except Exception as exc:
            entry["message"] = f"迁移失败：{exc}"
            log_lines.append(f"[失败] {addon.name}: {exc}")
            # 回滚
            if entry.get("backup_id"):
                try:
                    record = next((r for r in created if r.id == entry["backup_id"]), None)
                    if record and Path(record.archive_path).exists():
                        temp = Path(tempfile.mkdtemp(prefix="bm_mig_rollback_"))
                        _extract_payload(Path(record.archive_path), temp)
                        candidates = list(temp.iterdir())
                        if candidates:
                            dest = Path(entry["target"])
                            if dest.exists():
                                shutil.rmtree(dest) if dest.is_dir() else dest.unlink()
                            shutil.move(str(candidates[0]), str(dest))
                            entry["message"] += "（已回滚目标目录原有插件）"
                        shutil.rmtree(temp, ignore_errors=True)
                except Exception as rollback_exc:
                    entry["message"] += f"；回滚失败：{rollback_exc}"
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
