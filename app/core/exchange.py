"""环境包导入导出和官方 Windows ZIP 下载。"""
import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from urllib.request import urlopen

from app.core import live_bridge, prefs_backup, backup, addon_scan
from app.core.file_ops import replace_item, target_path, serialized
from app.core.installer import install_root
from app.models import version_key

SITE = "https://download.blender.org/release/"


def read_package(package, version):
    plan, used = [], set()
    with zipfile.ZipFile(package) as z:
        manifest = json.loads(z.read("manifest.json"))
        env = manifest.get("environment", {})
        if not env.get("included") or manifest.get("app") != "Blender 管家":
            raise ValueError("请选择管家导出的完整环境 ZIP")
        if version_key(manifest["version"])[:2] != version.major_minor:
            raise ValueError("仅支持相同主、次版本恢复。跨版本请使用插件迁移。")
        if z.testzip() is not None or not z.getinfo("userpref.blend").file_size:
            raise ValueError("环境包不完整")
        for item in env["items"]:
            kind = item.get("kind")
            if kind not in ("extension", "legacy", "module") or item.get("error") or item.get("missing"):
                raise ValueError("环境包中有不完整的插件，已停止")
            dest = target_path(install_root(version, kind), item["folder_name"])
            prefix = item["payload_prefix"]
            members = prefs_backup._zip_members(z, prefix)
            if (not prefix.startswith("addons/") or not members or len(members) != item["file_count"]
                    or dest in used or dest.name.startswith(".")):
                raise ValueError(f"清单不完整或目标重复 · {dest.name}")
            if kind == "module":
                if set(members) != {dest.name} or dest.suffix.lower() != ".py":
                    raise ValueError(f"无效的单文件插件 · {dest.name}")
            elif ("blender_manifest.toml" if kind == "extension" else "__init__.py") not in members:
                raise ValueError(f"插件结构不完整 · {dest.name}")
            used.add(dest)
            plan.append((item, dest, dest.exists()))
    return plan


@serialized
def export_package(store, version, extra, dest):
    if live_bridge.is_running(version):
        raise ValueError("请先关闭该版本 Blender，确保偏好已保存。")
    if Path(dest).exists():
        raise FileExistsError("文件已存在，请选择新文件名")
    rec = prefs_backup.create_snapshot(store, version, "导出完整环境", permanent=True,
                                       include_addons=True, extra_dirs=extra)
    plan = read_package(rec["archive_path"], version)
    replace_item(rec["archive_path"], dest, False)
    return f"已导出偏好和 {len(plan)} 个本地插件\n{dest}"


@serialized
def import_package(store, version, path, plan, with_prefs, overwrite):
    if live_bridge.is_running(version):
        raise ValueError("请先关闭该版本 Blender")
    if plan != read_package(path, version):
        raise ValueError("环境包或目标位置已变化，请重新预览。")
    success = 0
    skipped = 0
    errors = []
    with zipfile.ZipFile(path) as z:
        for item, dest, exists in plan:
            if exists and not overwrite:
                skipped += 1
                continue
            try:
                def protect(current):
                    original = addon_scan.preview_addon(current)
                    if not original:
                        raise ValueError("无法识别目标文件")
                    store.add_backup(backup.backup_addon(original, version,
                                      store.settings["backup_dir"], "环境导入前"))
                with tempfile.TemporaryDirectory() as tmp:
                    prefs_backup._extract_members(z, item["payload_prefix"], Path(tmp))
                    src = Path(tmp) / dest.name if item["kind"] == "module" else Path(tmp)
                    replace_item(src, dest, overwrite, protect)
                success += 1
            except Exception as exc:
                errors.append(f"{dest.name} · {exc}")
    result = f"已导入 {success} 个插件，跳过 {skipped} 个，失败 {len(errors)} 个。"
    if errors:
        raise RuntimeError(result + "\n偏好未更改。\n" + "\n".join(errors[:8]))
    if with_prefs:
        ok, message = prefs_backup.restore_snapshot(store, {"archive_path": str(path)}, version)
        if not ok:
            raise RuntimeError(result + "\n" + message)
        result += "\n" + message
    return result


def _read(url, limit=3000000):
    with urlopen(url, timeout=20) as response:
        if not response.geturl().startswith(SITE):
            raise ValueError("下载地址不是 Blender 官方站点")
        return response.read(limit).decode("utf-8", "replace")


def releases():
    names = set(re.findall(r'href="(Blender[3-9]\.\d+)/"', _read(SITE)))
    if not names:
        raise ValueError("未读取到官方版本列表")
    return sorted(names, key=version_key, reverse=True)


def windows_files(branch):
    if not re.fullmatch(r"Blender[3-9]\.\d+", branch):
        raise ValueError("无效的版本系列")
    page = _read(SITE + branch + "/")
    names = set(re.findall(r'href="(blender-\d+\.\d+\.\d+-windows-(?:x64|arm64)\.zip)"', page))
    if not names:
        raise ValueError("该系列没有找到适用的 Windows ZIP。")
    return sorted(names, key=version_key, reverse=True)


def download(branch, filename, folder, progress, cancel):
    if not re.fullmatch(r"Blender[3-9]\.\d+", branch):
        raise ValueError("无效的版本系列")
    match = re.fullmatch(r"(blender-\d+\.\d+\.\d+)-windows-(?:x64|arm64)\.zip", filename)
    if not match:
        raise ValueError("无效的 Windows 文件名")
    dest = target_path(folder, filename)
    if dest.exists():
        raise FileExistsError("文件已经存在，请选择其他位置。")
    url = SITE + branch + "/"
    checksums = _read(url + match[1] + ".sha256")
    line = re.search(r"(?m)^([a-fA-F0-9]{64})[ \t]+\*?" + re.escape(filename) + r"\s*$", checksums)
    if not line:
        raise ValueError("未在官方清单中找到对应 SHA-256，未下载。")
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(prefix=".bm_download_", dir=folder) as tmp:
        partial = Path(tmp) / filename
        with urlopen(url + filename, timeout=30) as response, partial.open("xb") as f:
            if not response.geturl().startswith(SITE):
                raise ValueError("下载地址已更改")
            total = int(response.headers.get("Content-Length", 0)) // 1048576
            while block := response.read(1048576):
                if cancel.is_set():
                    raise InterruptedError("已取消下载")
                digest.update(block)
                f.write(block)
                progress(f"已下载 {f.tell() // 1048576} / {total or '?'} MB")
        if digest.hexdigest() != line[1].lower():
            raise ValueError("文件与官方校验值不符，已放弃。")
        if cancel.is_set():
            raise InterruptedError("已取消下载")
        partial.rename(dest)
    return f"已通过官方 SHA-256 校验\n{dest}\n解压后，可在「Blender 版本」中添加 blender.exe。"
