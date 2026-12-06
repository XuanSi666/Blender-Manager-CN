"""ZIP / 文件夹 / 单文件插件安装，包含结构识别、类型判断、重复检测与安全解压。"""
from __future__ import annotations

import ast
import json
import re
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

try:
    import tomllib
except Exception:  # pragma: no cover
    tomllib = None  # type: ignore

from app.models import AddonInfo, BlenderVersion

IGNORED_PARTS = {"__MACOSX", "__pycache__", ".DS_Store", "Thumbs.db", ".git"}


@dataclass
class ArchiveAnalysis:
    zip_path: str
    kind: str = "unknown"          # extension / legacy / module / unknown
    root_prefix: str = ""          # 插件根目录在压缩包内的相对路径，空表示压缩包根
    plugin_name: str = ""
    module_name: str = ""
    version: str = "未知"
    has_manifest: bool = False
    has_bl_info: bool = False
    file_count: int = 0
    size_bytes: int = 0
    notes: list[str] = field(default_factory=list)
    manifest: dict[str, Any] = field(default_factory=dict)
    bl_info: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> str:
        kind = {"extension": "新版扩展（blender_manifest.toml）", "legacy": "传统插件（bl_info）",
                "module": "单文件插件", "unknown": "无法识别"}.get(self.kind, self.kind)
        return f"{kind} · {self.file_count} 个文件 · {self.size_bytes / 1024:.0f} KB"


def _safe_zip_names(zip_file: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    items = []
    for info in zip_file.infolist():
        name = info.filename.replace("\\", "/")
        parts = [p for p in name.split("/") if p]
        if not parts:
            continue
        if any(p in IGNORED_PARTS for p in parts):
            continue
        if name.startswith("/") or ".." in parts or re.match(r"^[A-Za-z]:", name):
            continue
        items.append(info)
    return items


def _read_manifest_from_dir(folder: Path) -> dict[str, Any]:
    manifest = folder / "blender_manifest.toml"
    if not manifest.exists() or tomllib is None:
        return {}
    try:
        return tomllib.loads(manifest.read_text("utf-8", errors="ignore"))
    except Exception:
        return {}


def _bl_info_from_file(py: Path) -> dict[str, Any]:
    try:
        text = py.read_text("utf-8", errors="ignore")
        tree = ast.parse(text)
    except Exception:
        return {}
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Name) and target.id == "bl_info":
                try:
                    value = ast.literal_eval(node.value)
                    return value if isinstance(value, dict) else {}
                except Exception:
                    return {}
    return {}


def analyze_zip(zip_path: str | Path) -> ArchiveAnalysis:
    path = Path(zip_path)
    analysis = ArchiveAnalysis(zip_path=str(path))
    if not path.exists():
        analysis.notes.append("文件不存在")
        return analysis
    try:
        with zipfile.ZipFile(path) as zf:
            infos = _safe_zip_names(zf)
            files = [i for i in infos if not i.is_dir()]
            analysis.file_count = len(files)
            analysis.size_bytes = sum(max(0, i.file_size) for i in files)
            names = [i.filename.replace("\\", "/") for i in infos]
            top_dirs = {n.split("/")[0] for n in names if "/" in n}
            root_files = [n for n in names if "/" not in n and not n.endswith("/")]

            manifest_entries = [n for n in names if n.lower().endswith("blender_manifest.toml")]
            init_entries = [n for n in names if n.lower().endswith("__init__.py")]
            py_entries = [n for n in names if n.lower().endswith(".py")]

            # 识别插件根目录
            if manifest_entries:
                best = sorted(manifest_entries, key=lambda n: n.count("/"))[0]
                analysis.root_prefix = str(Path(best).parent.as_posix()) if "/" in best else ""
                analysis.has_manifest = True
                analysis.kind = "extension"
            elif init_entries:
                # 优先最浅的 __init__.py；若根目录有 __init__.py 则插件就是压缩包根
                best = sorted(init_entries, key=lambda n: n.count("/"))[0]
                analysis.root_prefix = str(Path(best).parent.as_posix()) if "/" in best else ""
                analysis.has_bl_info = True
                analysis.kind = "legacy"
            elif len(py_entries) == 1 and not top_dirs:
                analysis.kind = "module"
                analysis.root_prefix = ""
            elif len(top_dirs) == 1:
                analysis.root_prefix = next(iter(top_dirs))
                analysis.kind = "legacy" if any(n.startswith(analysis.root_prefix + "/") and n.endswith("__init__.py") for n in names) else "unknown"
            else:
                analysis.kind = "unknown"

            # 读取清单 / bl_info
            if analysis.kind == "extension":
                prefix = analysis.root_prefix
                manifest_name = (prefix + "/" if prefix else "") + "blender_manifest.toml"
                try:
                    raw = zf.read(manifest_name)
                    analysis.manifest = tomllib.loads(raw.decode("utf-8", errors="ignore")) if tomllib else {}
                except Exception as exc:
                    analysis.notes.append(f"清单读取失败：{exc}")
            init_name = None
            if analysis.kind in {"legacy", "extension"}:
                prefix = analysis.root_prefix
                candidate = (prefix + "/" if prefix else "") + "__init__.py"
                if candidate in names:
                    init_name = candidate
            if init_name:
                try:
                    raw = zf.read(init_name).decode("utf-8", errors="ignore")
                    tree = ast.parse(raw)
                    for node in tree.body:
                        targets = node.targets if isinstance(node, ast.Assign) else (
                            [node.target] if isinstance(node, ast.AnnAssign) and node.value is not None else [])
                        for target in targets:
                            if isinstance(target, ast.Name) and target.id == "bl_info":
                                try:
                                    value = ast.literal_eval(node.value)
                                    if isinstance(value, dict):
                                        analysis.bl_info = value
                                        analysis.has_bl_info = True
                                except Exception:
                                    pass
                except Exception:
                    pass

            # 单文件 zip
            if analysis.kind == "module":
                py = py_entries[0].split("/")[-1]
                analysis.module_name = Path(py).stem
                analysis.plugin_name = analysis.module_name
            elif analysis.kind == "extension":
                analysis.module_name = str(analysis.manifest.get("id") or Path(analysis.root_prefix).name or path.stem)
                analysis.plugin_name = str(analysis.manifest.get("name") or analysis.module_name)
                analysis.version = str(analysis.manifest.get("version") or "未知")
            elif analysis.kind == "legacy":
                folder_name = Path(analysis.root_prefix).name if analysis.root_prefix else path.stem
                analysis.module_name = folder_name
                analysis.plugin_name = str(analysis.bl_info.get("name") or folder_name)
                ver = analysis.bl_info.get("version")
                if isinstance(ver, (tuple, list)):
                    analysis.version = ".".join(str(x) for x in ver)
                elif ver:
                    analysis.version = str(ver)

            if analysis.kind == "unknown":
                analysis.notes.append("压缩包内未找到 blender_manifest.toml、__init__.py 或单个 .py 插件")
            if analysis.kind == "legacy" and analysis.has_manifest:
                analysis.notes.append("同时存在清单与传统结构，按扩展处理")
            nested = [n for n in init_entries if n.count("/") > 1 and not analysis.root_prefix]
            if nested:
                analysis.notes.append("检测到多层目录，已按最外层插件目录处理")
    except zipfile.BadZipFile:
        analysis.notes.append("不是有效的 ZIP 文件")
    except Exception as exc:
        analysis.notes.append(f"分析失败：{exc}")
    if not analysis.module_name:
        analysis.module_name = path.stem
        analysis.plugin_name = analysis.plugin_name or path.stem
    return analysis


def install_root(version: BlenderVersion, kind: str, mode: str = "auto") -> Path:
    """根据插件类型与目标 Blender 版本选择安装目录。"""
    if mode.startswith("dir:"):
        raw = mode[4:].strip()
        if not raw:
            raise ValueError("未指定插件安装目录")
        root = Path(raw).expanduser()
        root.mkdir(parents=True, exist_ok=True)
        return root
    if mode == "auto":
        mode = "extension" if kind == "extension" else "legacy"
    if mode == "extension":
        if version.major_minor < (4, 2):
            raise ValueError(f"Blender {version.version} 没有 Extensions 系统，请改装为传统插件目录")
        repo = (version.repo_dirs or {}).get("user_default")
        root = Path(repo) if repo else (Path(version.extensions_dir) if version.extensions_dir else None)
        if not root:
            raise ValueError("未能确定该 Blender 版本的 Extensions 用户目录")
        root.mkdir(parents=True, exist_ok=True)
        return root
    if not version.addons_dir:
        raise ValueError("未能确定该 Blender 版本的传统插件目录")
    root = Path(version.addons_dir)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _sanitize_folder(name: str) -> str:
    name = name.strip().replace(" ", "_").replace("-", "_")
    name = re.sub(r"[^0-9A-Za-z_.\u4e00-\u9fff]", "_", name)
    return name.strip("_") or "plugin"


def _safe_extract(zf: zipfile.ZipFile, dest: Path, strip_prefix: str = "") -> None:
    dest = dest.resolve()
    for info in _safe_zip_names(zf):
        name = info.filename.replace("\\", "/")
        if strip_prefix:
            if not name.startswith(strip_prefix + "/"):
                continue
            name = name[len(strip_prefix) + 1:]
        if not name or name.endswith("/"):
            continue
        target = (dest / name).resolve()
        if dest not in target.parents and target != dest:
            raise ValueError("压缩包包含越界路径，已阻止解压")
        target.parent.mkdir(parents=True, exist_ok=True)
        if info.is_dir():
            continue
        with zf.open(info) as source, open(target, "wb") as handle:
            shutil.copyfileobj(source, handle)


def _write_install_log(log_dir: str, title: str, lines: Iterable[str]) -> str:
    try:
        base = Path(log_dir) if log_dir else Path(tempfile.gettempdir()) / "BlenderManagerLogs"
        base.mkdir(parents=True, exist_ok=True)
        path = base / f"install_{time.strftime('%Y%m%d_%H%M%S')}.log"
        path.write_text("\n".join([f"Blender 管家 V1 安装日志", title,
                                   f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}", *lines]), "utf-8")
        return str(path)
    except Exception:
        return ""


def install_zip(version: BlenderVersion, zip_path: str, mode: str, overwrite: bool,
                before_replace: Callable[[Path, AddonInfo], str] | None, log_dir: str,
                analysis: ArchiveAnalysis | None = None) -> dict[str, Any]:
    """安装 ZIP。before_replace 用于覆盖前备份，返回备份记录 id。"""
    analysis = analysis or analyze_zip(zip_path)
    output: dict[str, Any] = {"ok": False, "message": "", "installed_path": "", "module": "",
                              "kind": analysis.kind, "backup_id": "", "log_path": "", "analysis": analysis}
    if analysis.kind == "unknown":
        output["message"] = "无法识别插件结构：" + ("；".join(analysis.notes) or "未知格式")
        output["log_path"] = _write_install_log(log_dir, f"安装失败：{zip_path}", [output["message"]])
        return output

    temp_root = Path(tempfile.mkdtemp(prefix="bm_install_"))
    try:
        target_root = install_root(version, analysis.kind, mode)
        folder = _sanitize_folder(analysis.module_name)
        if analysis.kind == "extension":
            # 扩展目录名优先使用清单 id，保证 bl_ext.user_default.<id> 模块名与目录一致
            folder = _sanitize_folder(analysis.manifest.get("id") or analysis.module_name)
        elif analysis.root_prefix:
            folder = _sanitize_folder(Path(analysis.root_prefix).name)
        dest = target_root / folder
        if dest.exists() and not overwrite:
            output["message"] = f"目标位置已存在同名插件：{dest}"
            return output

        with zipfile.ZipFile(zip_path) as zf:
            _safe_extract(zf, temp_root, analysis.root_prefix)

        payload = temp_root
        if not any(payload.iterdir()):
            raise ValueError("压缩包没有可安装的文件")

        backup_id = ""
        if dest.exists():
            if before_replace:
                info = AddonInfo(name=analysis.plugin_name, module=analysis.module_name,
                                 path=str(dest), kind=analysis.kind, version=analysis.version)
                backup_id = before_replace(dest, info)
            shutil.rmtree(dest) if dest.is_dir() else dest.unlink()

        # 单文件插件：直接复制 .py
        if analysis.kind == "module" and not analysis.root_prefix:
            files = [p for p in payload.iterdir() if p.is_file() and p.suffix == ".py"]
            if len(files) != 1:
                raise ValueError("单文件插件压缩包应只包含一个 .py 文件")
            dest_file = target_root / files[0].name
            if dest_file.exists() and overwrite:
                if before_replace and not backup_id:
                    info = AddonInfo(name=files[0].stem, module=files[0].stem, path=str(dest_file), kind="module")
                    backup_id = before_replace(dest_file, info)
                dest_file.unlink()
            shutil.copy2(files[0], dest_file)
            installed = dest_file
            module = files[0].stem
        else:
            if dest.exists():
                shutil.rmtree(dest, ignore_errors=True)
            shutil.copytree(payload, dest)
            installed = dest
            module = analysis.module_name
            if analysis.kind == "extension":
                manifest = _read_manifest_from_dir(dest)
                if not manifest:
                    raise ValueError("安装后的目录缺少可解析的 blender_manifest.toml")

        output.update({"ok": True, "installed_path": str(installed), "module": module,
                       "backup_id": backup_id,
                       "message": f"安装成功：{installed}"})
        output["log_path"] = _write_install_log(
            log_dir, f"安装 {analysis.plugin_name}",
            [f"源文件：{zip_path}", f"类型：{analysis.kind}", f"目标目录：{target_root}",
             f"安装位置：{installed}", f"覆盖备份记录：{backup_id or '无'}"])
    except Exception as exc:
        output["message"] = f"安装失败：{exc}"
        output["log_path"] = _write_install_log(log_dir, f"安装失败：{zip_path}", [str(exc)])
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
    return output


def install_folder(version: BlenderVersion, folder: str, mode: str, overwrite: bool,
                   before_replace: Callable[[Path, AddonInfo], str] | None, log_dir: str) -> dict[str, Any]:
    src = Path(folder)
    output: dict[str, Any] = {"ok": False, "message": "", "installed_path": "", "module": "",
                              "kind": "unknown", "backup_id": "", "log_path": ""}
    try:
        if not src.is_dir():
            raise ValueError("选择的不是文件夹")
        manifest = _read_manifest_from_dir(src)
        bl_info = _bl_info_from_file(src / "__init__.py") if (src / "__init__.py").exists() else {}
        kind = "extension" if manifest else ("legacy" if (src / "__init__.py").exists() else "unknown")
        output["kind"] = kind
        if kind == "unknown":
            raise ValueError("文件夹内没有 __init__.py 或 blender_manifest.toml，不能识别为 Blender 插件")
        name = str(manifest.get("name") or bl_info.get("name") or src.name)
        version_text = str(manifest.get("version") or ".".join(map(str, bl_info.get("version", ()))) or "未知")
        target_root = install_root(version, kind, mode)
        folder_name = str(manifest.get("id") or src.name) if kind == "extension" else src.name
        dest = target_root / _sanitize_folder(folder_name)
        if dest.exists():
            if not overwrite:
                raise ValueError(f"目标位置已存在同名插件：{dest}")
            if before_replace:
                info = AddonInfo(name=name, module=src.name, path=str(dest), kind=kind, version=version_text)
                output["backup_id"] = before_replace(dest, info)
            shutil.rmtree(dest)
        shutil.copytree(src, dest)
        output.update({"ok": True, "installed_path": str(dest), "module": dest.name,
                       "message": f"安装成功：{dest}"})
        output["log_path"] = _write_install_log(log_dir, f"安装文件夹 {name}",
                                                [f"源：{src}", f"类型：{kind}", f"目标：{dest}"])
    except Exception as exc:
        output["message"] = f"安装失败：{exc}"
        output["log_path"] = _write_install_log(log_dir, f"安装文件夹失败：{folder}", [str(exc)])
    return output


def install_py(version: BlenderVersion, py_path: str, overwrite: bool,
               before_replace: Callable[[Path, AddonInfo], str] | None, log_dir: str) -> dict[str, Any]:
    src = Path(py_path)
    output: dict[str, Any] = {"ok": False, "message": "", "installed_path": "", "module": "",
                              "kind": "module", "backup_id": "", "log_path": ""}
    try:
        if not src.is_file() or src.suffix.lower() != ".py":
            raise ValueError("选择的不是 .py 文件")
        target_root = install_root(version, "module", "legacy")
        dest = target_root / src.name
        if dest.exists():
            if not overwrite:
                raise ValueError(f"目标位置已存在同名插件文件：{dest}")
            if before_replace:
                info = AddonInfo(name=src.stem, module=src.stem, path=str(dest), kind="module")
                output["backup_id"] = before_replace(dest, info)
            dest.unlink()
        shutil.copy2(src, dest)
        output.update({"ok": True, "installed_path": str(dest), "module": src.stem,
                       "message": f"安装成功：{dest}"})
        output["log_path"] = _write_install_log(log_dir, f"安装单文件 {src.name}",
                                                [f"源：{src}", f"目标：{dest}"])
    except Exception as exc:
        output["message"] = f"安装失败：{exc}"
        output["log_path"] = _write_install_log(log_dir, f"安装单文件失败：{py_path}", [str(exc)])
    return output


def find_duplicates(version: BlenderVersion, module: str, extra_dirs: Iterable[str] = ()) -> list[str]:
    from app.core.addon_scan import scan_version
    return [a.path for a in scan_version(version, extra_dirs) if a.module == module]
