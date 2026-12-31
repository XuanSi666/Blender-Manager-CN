"""领域模型：Blender 版本、插件、测试记录、备份记录。

所有对象都能无损序列化为 JSON；读取旧版数据时容忍缺字段。
"""
from __future__ import annotations

import re
import time
import uuid
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any

STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"
STATUS_ERROR = "error"
STATUS_UNTESTED = "untested"

STATUS_LABELS = {
    STATUS_SUCCESS: "加载成功",
    STATUS_FAILED: "加载失败",
    STATUS_ERROR: "测试异常",
    STATUS_UNTESTED: "未测试",
}

STATUS_COLORS = {
    STATUS_SUCCESS: "#3ecf8e",
    STATUS_FAILED: "#ff6b6b",
    STATUS_ERROR: "#f2c14e",
    STATUS_UNTESTED: "#7c8ba1",
}

KIND_LABELS = {
    "legacy": "传统插件",
    "extension": "扩展",
    "module": "单文件插件",
    "unknown": "未知类型",
}


def new_id() -> str:
    return uuid.uuid4().hex


def version_key(text: str) -> tuple[int, ...]:
    """把 '4.5.11 LTS' 这类文本转成可比较的版本元组。"""
    nums = re.findall(r"\d+", str(text or ""))
    return tuple(int(x) for x in nums[:3]) if nums else (0,)


def format_time(ts: float | None) -> str:
    if not ts:
        return "—"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


@dataclass
class BlenderVersion:
    version: str
    exe: str
    verified: bool = False
    uid: str = field(default_factory=new_id)
    version_tuple: list[int] = field(default_factory=list)
    python_version: str = ""
    addons_dir: str = ""
    extensions_dir: str = ""
    config_dir: str = ""
    scripts_dir: str = ""
    repo_dirs: dict[str, str] = field(default_factory=dict)
    repo_names: dict[str, str] = field(default_factory=dict)
    bundled_addons: list[str] = field(default_factory=list)
    bundled_extensions: list[str] = field(default_factory=list)
    detected_at: float = 0.0
    note: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "BlenderVersion":
        data = dict(raw or {})
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        obj = cls(
            version=str(data.get("version", "版本未知")),
            exe=str(data.get("exe", "")),
            verified=bool(data.get("verified", False)),
            uid=str(data.get("uid") or new_id()),
        )
        for name in known - {"version", "exe", "verified", "uid"}:
            if name in data and data[name] is not None:
                setattr(obj, name, data[name])
        if not obj.version_tuple:
            obj.version_tuple = list(version_key(obj.version))
        return obj

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "exe": self.exe,
            "verified": self.verified,
            "uid": self.uid,
            "version_tuple": self.version_tuple,
            "python_version": self.python_version,
            "addons_dir": self.addons_dir,
            "extensions_dir": self.extensions_dir,
            "config_dir": self.config_dir,
            "scripts_dir": self.scripts_dir,
            "repo_dirs": self.repo_dirs,
            "repo_names": self.repo_names,
            "bundled_addons": self.bundled_addons,
            "bundled_extensions": self.bundled_extensions,
            "detected_at": self.detected_at,
            "note": self.note,
        }

    @property
    def short_version(self) -> str:
        nums = re.findall(r"\d+", self.version)
        return ".".join(nums[:2]) if len(nums) >= 2 else self.version

    @property
    def major_minor(self) -> tuple[int, int]:
        nums = [int(x) for x in re.findall(r"\d+", self.version)[:2]]
        while len(nums) < 2:
            nums.append(0)
        return nums[0], nums[1]


@dataclass
class AddonInfo:
    name: str
    module: str
    path: str
    kind: str = "legacy"
    version: str = "未知"
    author: str = ""
    description: str = ""
    category: str = "未分类"
    tags: list[str] = field(default_factory=list)
    blender_min: str | None = None
    blender_max: str | None = None
    source: str = "未声明"
    is_dir: bool = True
    readonly: bool = False
    repo: str = ""
    has_manifest: bool = False
    has_bl_info: bool = False
    file_count: int = 0
    size_bytes: int = 0
    fingerprint: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out = {f: getattr(self, f) for f in self.__dataclass_fields__}  # type: ignore[attr-defined]
        return out

    @property
    def type_label(self) -> str:
        return KIND_LABELS.get(self.kind, "未知类型")

    @property
    def enabled_hint(self) -> str:
        return "bl_ext." + self.repo + "." + Path(self.path).name if self.kind == "extension" and self.repo else self.module


@dataclass
class TestResult:
    id: str
    module: str
    addon_name: str
    addon_version: str
    kind: str
    blender_version: str
    exe: str
    addon_path: str
    fingerprint: str
    status: str
    message: str = ""
    tested_at: float = 0.0
    duration_ms: int = 0
    exit_code: int | None = None
    log_path: str = ""
    timed_out: bool = False
    trigger: str = "manual"
    stale: bool = False
    stale_reason: str = ""
    cleanup_warning: str = ""
    reuse_key: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "TestResult":
        data = dict(raw or {})
        return cls(
            id=str(data.get("id") or new_id()),
            module=str(data.get("module", "")),
            addon_name=str(data.get("addon_name", data.get("module", ""))),
            addon_version=str(data.get("addon_version", "未知")),
            kind=str(data.get("kind", "legacy")),
            blender_version=str(data.get("blender_version", "")),
            exe=str(data.get("exe", "")),
            addon_path=str(data.get("addon_path", "")),
            fingerprint=str(data.get("fingerprint", "")),
            status=str(data.get("status", STATUS_UNTESTED)),
            message=str(data.get("message", "")),
            tested_at=float(data.get("tested_at", 0) or 0),
            duration_ms=int(data.get("duration_ms", 0) or 0),
            exit_code=data.get("exit_code"),
            log_path=str(data.get("log_path", "")),
            timed_out=bool(data.get("timed_out", False)),
            reuse_key=str(data.get("reuse_key") or ""),
            cleanup_warning=str(data.get("cleanup_warning") or ""),
            trigger=str(data.get("trigger", "manual")),
            stale=bool(data.get("stale", False)),
            stale_reason=str(data.get("stale_reason", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "module": self.module,
            "addon_name": self.addon_name,
            "addon_version": self.addon_version,
            "kind": self.kind,
            "blender_version": self.blender_version,
            "exe": self.exe,
            "addon_path": self.addon_path,
            "fingerprint": self.fingerprint,
            "status": self.status,
            "message": self.message,
            "tested_at": self.tested_at,
            "duration_ms": self.duration_ms,
            "exit_code": self.exit_code,
            "log_path": self.log_path,
            "timed_out": self.timed_out,
            "cleanup_warning": self.cleanup_warning,
            **({"reuse_key": self.reuse_key} if self.reuse_key else {}),
            "trigger": self.trigger,
            "stale": self.stale,
            "stale_reason": self.stale_reason,
        }

    @property
    def status_label(self) -> str:
        base = STATUS_LABELS.get(self.status, self.status)
        if self.cleanup_warning:
            base += "（收尾警告）"
        return base + ("（可能失效）" if self.stale else "")


@dataclass
class BackupRecord:
    id: str
    archive_path: str
    module: str
    addon_name: str
    addon_version: str
    kind: str
    blender_version: str
    source_path: str
    created_at: float
    size_bytes: int = 0
    note: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "BackupRecord":
        data = dict(raw or {})
        return cls(
            id=str(data.get("id") or new_id()),
            archive_path=str(data.get("archive_path", "")),
            module=str(data.get("module", "")),
            addon_name=str(data.get("addon_name", data.get("module", ""))),
            addon_version=str(data.get("addon_version", "未知")),
            kind=str(data.get("kind", "legacy")),
            blender_version=str(data.get("blender_version", "")),
            source_path=str(data.get("source_path", "")),
            created_at=float(data.get("created_at", 0) or 0),
            size_bytes=int(data.get("size_bytes", 0) or 0),
            note=str(data.get("note", "")),
            extra=data.get("extra", {}) or {},
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "archive_path": self.archive_path,
            "module": self.module,
            "addon_name": self.addon_name,
            "addon_version": self.addon_version,
            "kind": self.kind,
            "blender_version": self.blender_version,
            "source_path": self.source_path,
            "created_at": self.created_at,
            "size_bytes": self.size_bytes,
            "note": self.note,
            "extra": self.extra,
        }
