"""manager.json 的读写、schema 升级与查询。

第一版数据结构：
    {"versions": [{"version": ..., "exe": ..., "verified": ...}], "settings": {}}
V2 在保留原有字段的基础上追加 schema_version / tests / backups / settings 默认项，
不会丢失旧用户已经登记的 Blender 版本。
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import tempfile
import time
from pathlib import Path
from typing import Any

from app.config import is_portable, APP_VERSION, SCHEMA_VERSION, bootstrap_dir, default_settings
from app.models import BackupRecord, BlenderVersion, TestResult, new_id


def config_root() -> Path:
    """返回当前 manager.json 所在目录（支持用户更改数据库位置）。"""
    base = bootstrap_dir()
    pointer = base / "location.txt"
    if pointer.exists():
        try:
            target = Pointer(pointer).resolve()
            if target:
                return target
        except Exception:
            pass
    return base


class Pointer:
    def __init__(self, path: Path):
        self.path = path

    def resolve(self) -> Path | None:
        text = self.path.read_text("utf-8", errors="ignore").strip()
        if not text:
            return None
        path = Path(text)
        if path.is_dir():
            return path
        return None


def db_path() -> Path:
    return config_root() / "manager.json"


class CorruptDatabaseError(RuntimeError):
    """数据库损坏保护中，拒绝隐式覆盖原始 manager.json。"""


def _empty_data() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "app_version": APP_VERSION,
        "created_at": time.time(),
        "versions": [],
        "tests": [],
        "backups": [],
        "settings": default_settings(),
        "migration_log": [],
    }


def _read_valid_json(path: Path) -> dict[str, Any] | None:
    """读取并校验一个 JSON 数据库文件；无效时返回 None。"""
    try:
        text = path.read_text("utf-8")
        raw = json.loads(text)
    except Exception:
        return None
    return raw if isinstance(raw, dict) else None


class Store:
    """JSON 数据仓库。所有写操作立即落盘，写盘采用临时文件替换。"""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else db_path()
        self.data: dict[str, Any] = _empty_data()
        self.load_error = ""
        self.corrupt_path = ""
        self.recovered_from = ""
        self.database_corrupt = False
        self._lock = threading.RLock()
        self._revision = 0
        self.load()

    # ---------- 读写 ----------
    def load(self) -> None:
        self._revision += 1
        self.load_error = ""
        self.corrupt_path = ""
        self.recovered_from = ""
        self.database_corrupt = False
        if not self.path.exists():
            self.data = self._migrate({})
            self.save()
            return

        try:
            text = self.path.read_text("utf-8")
            raw = json.loads(text)
            if not isinstance(raw, dict):
                raise ValueError("manager.json 顶层不是对象")
        except Exception as exc:
            # 损坏保护：原始文件原样保留，绝不立刻用空数据库覆盖
            self.database_corrupt = True
            self.corrupt_path = self._preserve_corrupt()
            self.load_error = (
                f"读取 manager.json 失败：{exc}\n"
                f"原始损坏文件已保留：{self.corrupt_path}\n"
                "为避免数据丢失，程序不会自动用空数据库覆盖原文件。")
            backup = self._find_recovery_backup()
            if backup is not None:
                recovered = _read_valid_json(backup) or {}
                self.data = self._migrate(recovered)
                self.recovered_from = str(backup)
                self.load_error += f"\n已从备份 {backup} 载入可恢复数据（尚未写回）。"
            else:
                self.data = self._migrate({})
                self.load_error += "\n未找到可用备份，当前仅显示空数据，原文件未被覆盖。"
            return

        self.data = self._migrate(raw)
        self.save()

    def _preserve_corrupt(self) -> str:
        """把损坏文件复制成带时间戳的副本，返回副本路径；原文件保持不动。"""
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime())
        target = self.path.with_name(f"{self.path.stem}.corrupt_{stamp}{self.path.suffix}")
        index = 1
        while target.exists():
            target = self.path.with_name(
                f"{self.path.stem}.corrupt_{stamp}_{index}{self.path.suffix}")
            index += 1
        try:
            shutil.copy2(self.path, target)
            return str(target)
        except Exception:
            return ""

    def candidate_backups(self) -> list[Path]:
        """可用于恢复的数据库备份候选（按修改时间从新到旧）。"""
        base = self.path.parent
        names = [
            "manager_v1_backup.json",
            "manager.backup.json",
            "manager.json.bak",
            "manager.bak",
        ]
        items: list[Path] = []
        for name in names:
            path = base / name
            if path.is_file() and path.resolve() != self.path.resolve():
                items.append(path)
        try:
            items.extend(
                path for path in base.glob(f"{self.path.stem}.backup*{self.path.suffix}")
                if path.is_file() and path.resolve() != self.path.resolve()
            )
        except Exception:
            pass
        valid = [path for path in items if _read_valid_json(path) is not None]
        return sorted(set(valid), key=lambda p: p.stat().st_mtime, reverse=True)

    def _find_recovery_backup(self) -> Path | None:
        items = self.candidate_backups()
        return items[0] if items else None

    def resolve_corrupt(self, use_backup: bool = True) -> tuple[bool, str]:
        """在用户确认后处理损坏数据库。

        两种方式都会保留损坏文件：
        - use_backup=True：用可用备份恢复；
        - use_backup=False：保留损坏文件并新建空数据库。
        """
        with self._lock:
            if not self.database_corrupt:
                return True, "数据库状态正常，无需恢复。"
            if use_backup:
                backup = Path(self.recovered_from) if self.recovered_from else self._find_recovery_backup()
                raw = _read_valid_json(backup) if backup else None
                if raw is None:
                    return False, "没有找到可用的数据库备份，未做任何写入。"
                self.data = self._migrate(raw)
                note = f"已从数据库备份恢复：{backup}"
            else:
                self.data = self._migrate({})
                note = "已保留损坏文件并新建空数据库。"
            self.database_corrupt = False
            self.save(force=True)
            self.load_error = ""
            return True, note

    def _migrate(self, raw: dict[str, Any]) -> dict[str, Any]:
        data = _empty_data()
        if not raw:
            return data

        # 完全保留旧文件里的未知字段
        for key, value in raw.items():
            if key not in data:
                data[key] = value

        old_schema = int(raw.get("schema_version", 1) or 1)
        old_versions = raw.get("versions", [])
        if isinstance(old_versions, list):
            migrated_versions = []
            for item in old_versions:
                if not isinstance(item, dict):
                    continue
                version = BlenderVersion.from_dict(item)
                migrated_versions.append(version.to_dict())
            data["versions"] = migrated_versions

        settings = default_settings()
        old_settings = raw.get("settings", {})
        if isinstance(old_settings, dict):
            settings.update({k: v for k, v in old_settings.items() if v is not None})
        data["settings"] = settings

        data["tests"] = [TestResult.from_dict(x).to_dict() for x in raw.get("tests", []) if isinstance(x, dict)]
        data["backups"] = [BackupRecord.from_dict(x).to_dict() for x in raw.get("backups", []) if isinstance(x, dict)]
        if is_portable():
            base = bootstrap_dir().resolve()
            old = Path(settings.get("data_dir") or base)
            if old.is_absolute() and old != base and old.name.lower() == "data":
                for key, folder in (("backup_dir", "backups"), ("log_dir", "logs")):
                    if Path(settings.get(key) or "") == old / folder:
                        settings[key] = str(base / folder)
                for group, key, folder in (("backups", "archive_path", "backups"), ("tests", "log_path", "logs")):
                    for entry in data[group]:
                        p = Path(entry.get(key) or "")
                        if p.is_relative_to(old / folder):
                            entry[key] = str(base / p.relative_to(old))
            settings["data_dir"] = str(base)
        data["schema_version"] = SCHEMA_VERSION
        data["app_version"] = APP_VERSION

        if old_schema < SCHEMA_VERSION:
            data.setdefault("migration_log", []).append(
                {"from": old_schema, "to": SCHEMA_VERSION, "at": time.time(),
                 "versions": len(data["versions"]), "note": "保留第一版版本登记与设置"}
            )
            # 损坏保护期间不要用损坏文件覆盖已有的 v1 备份
            if self.path.exists() and not self.database_corrupt:
                try:
                    shutil.copy2(self.path, self.path.with_name("manager_v1_backup.json"))
                except Exception:
                    pass
        return data

    def save(self, force: bool = False) -> None:
        with self._lock:
            if self.database_corrupt and not force:
                raise CorruptDatabaseError(
                    "数据库处于损坏保护状态：原始 manager.json 未被覆盖。"
                    "请先调用 resolve_corrupt() 选择恢复备份或新建空数据库。")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            payload = json.dumps(self.data, ensure_ascii=False, separators=(",", ":"))
            tmp.write_text(payload, "utf-8")
            os.replace(tmp, self.path)

    # ---------- 设置 ----------
    @property
    def settings(self) -> dict[str, Any]:
        s = default_settings()
        saved = self.data.get("settings", {})
        if isinstance(saved, dict):
            s.update({k: v for k, v in saved.items() if v is not None})
        if not s.get("backup_dir"):
            s["backup_dir"] = str(bootstrap_dir() / "backups")
        if not s.get("log_dir"):
            s["log_dir"] = str(bootstrap_dir() / "logs")
        return s

    def update_settings(self, patch: dict[str, Any]) -> None:
        with self._lock:
            current = self.settings
            current.update(patch)
            self.data["settings"] = current
            self.save()

    # ---------- 版本 ----------
    @property
    def versions(self) -> list[BlenderVersion]:
        return [BlenderVersion.from_dict(x) for x in self.data.get("versions", []) if isinstance(x, dict)]

    def save_versions(self, versions: list[BlenderVersion]) -> None:
        self.data["versions"] = [v.to_dict() for v in versions]
        self.save()

    def upsert_version(self, version: BlenderVersion) -> None:
        items = self.data.setdefault("versions", [])
        for index, raw in enumerate(items):
            if str(raw.get("exe", "")).lower() == version.exe.lower():
                existing = BlenderVersion.from_dict(raw)
                version.uid = existing.uid
                items[index] = version.to_dict()
                break
        else:
            items.append(version.to_dict())
        self.save()

    def remove_version(self, exe: str) -> None:
        self.data["versions"] = [
            v for v in self.data.get("versions", [])
            if str(v.get("exe", "")).lower() != exe.lower()
        ]
        self.save()

    def find_version(self, exe: str) -> BlenderVersion | None:
        for v in self.versions:
            if v.exe.lower() == exe.lower():
                return v
        return None

    # ---------- 测试记录 ----------
    @property
    def test_revision(self) -> int:
        return self._revision

    @property
    def tests(self) -> list[TestResult]:
        return [TestResult.from_dict(x) for x in self.data.get("tests", []) if isinstance(x, dict)]

    @property
    def api_results(self) -> dict:
        results = self.data.get("api_results")
        return results if isinstance(results, dict) else {}

    def save_api_results(self, results: dict) -> None:
        """每个安装位置只留最近一次预检。单独保存，不参与实测复用。"""
        if not results:
            return
        with self._lock:
            old = self.api_results
            updated = {k: v for k, v in old.items() if k not in results}
            updated.update(results)
            self.data["api_results"] = dict(list(updated.items())[-5000:])
            try:
                self.save()
            except Exception:
                self.data["api_results"] = old
                raise
            self._revision += 1

    def add_test(self, result: TestResult) -> None:
        self.add_tests([result])

    def add_tests(self, results: list[TestResult]) -> None:
        if not results:
            return
        with self._lock:
            tests = self.data.setdefault("tests", [])
            self.data["tests"] = (tests + [r.to_dict() for r in results])[-5000:]
            try:
                self.save()
            except Exception:
                self.data["tests"] = tests
                raise
            self._revision += 1

    def latest_test(self, module: str, blender_version: str) -> TestResult | None:
        candidates = (TestResult.from_dict(t) for t in self.data.get("tests", [])
                      if isinstance(t, dict) and t.get("module") == module
                      and t.get("blender_version") == blender_version)
        return max(candidates, key=lambda t: t.tested_at, default=None)

    def tests_for_version(self, blender_version: str, limit: int = 0) -> list[TestResult]:
        items = sorted(
            [t for t in self.tests if t.blender_version == blender_version],
            key=lambda t: t.tested_at,
            reverse=True,
        )
        return items[:limit] if limit else items

    def recent_tests(self, limit: int = 10) -> list[TestResult]:
        return sorted(self.tests, key=lambda t: t.tested_at, reverse=True)[:limit]

    # ---------- 备份记录 ----------
    @property
    def backups(self) -> list[BackupRecord]:
        return [BackupRecord.from_dict(x) for x in self.data.get("backups", []) if isinstance(x, dict)]

    def add_backup(self, record: BackupRecord) -> None:
        with self._lock:
            records = self.data.setdefault("backups", [])
            records.append(record.to_dict())
            try:
                self.save()
            except Exception:
                records.pop()
                raise

    def find_backup(self, record_id: str) -> BackupRecord | None:
        for b in self.backups:
            if b.id == record_id:
                return b
        return None

    def remove_backup_record(self, record_id: str, delete_file: bool = False) -> None:
        with self._lock:
            record = next((b for b in self.backups if b.id == record_id), None)
            items = [b for b in self.data.get("backups", []) if str(b.get("id")) != record_id]
            self.data["backups"] = items
            self.save()
        if delete_file and record and Path(record.archive_path).exists():
            try:
                Path(record.archive_path).unlink()
            except Exception:
                pass

    # ---------- 数据库位置 ----------
    def relocate(self, new_dir: Path) -> Path:
        from app.core.file_ops import write_lock
        with write_lock, self._lock:
            new_dir = Path(new_dir).resolve()
            target = new_dir / "manager.json"
            if self.path.resolve() == target:
                return target
            source = self.path.parent.resolve() / "snapshots"
            dest = new_dir / "snapshots"
            if new_dir.is_relative_to(source) or target.exists() or dest.exists():
                raise ValueError("目标包含已有数据或位于快照内，请另选一个空文件夹。")
            self.save()
            new_dir.mkdir(parents=True, exist_ok=True)
            marker = bootstrap_dir() / "location.txt"
            with tempfile.TemporaryDirectory(prefix=".bm_move_", dir=new_dir) as tmp:
                stage = Path(tmp)
                shutil.copy2(self.path, stage / target.name)
                if source.is_dir():
                    copies = stage / "snapshots"
                    shutil.copytree(source, copies)
                    index = copies / "index.json"
                    if index.exists():
                        raw = json.loads(index.read_text("utf-8"))
                        rows = raw.get("snapshots") if isinstance(raw, dict) else raw
                        for row in rows:
                            path = Path(row.get("archive_path") or "")
                            if path.is_relative_to(source):
                                row["archive_path"] = str(dest / path.relative_to(source))
                        index.write_text(json.dumps(raw, ensure_ascii=False, indent=2), "utf-8")
                    copies.rename(dest)
                (stage / target.name).rename(target)
                temp = marker.with_name("location." + new_id() + ".tmp")
                temp.write_text(str(new_dir), "utf-8")
                os.replace(temp, marker)
            self.path = target
            return target


def new_record_id() -> str:
    return new_id()
