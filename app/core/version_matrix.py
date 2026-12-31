"""按实际目录匹配版本、预检与后台实测。两种结果单独保存。"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.core.compact_check import preview_key
from app.models import (STATUS_COLORS, STATUS_ERROR, STATUS_FAILED,
                        STATUS_SUCCESS, STATUS_UNTESTED, AddonInfo, BlenderVersion,
                        TestResult, format_time)

MISSING = "missing"

CHIP_COLORS = {
    STATUS_SUCCESS: STATUS_COLORS[STATUS_SUCCESS],
    STATUS_ERROR: STATUS_COLORS[STATUS_ERROR],
    STATUS_FAILED: STATUS_COLORS[STATUS_FAILED],
    STATUS_UNTESTED: "#8a97a8",
    MISSING: "#4b5768",
}

CHIP_LABELS = {
    STATUS_SUCCESS: "加载成功",
    STATUS_ERROR: "测试异常",
    STATUS_FAILED: "加载失败",
    STATUS_UNTESTED: "未检测",
    MISSING: "未安装",
}

API_LABELS = {
    STATUS_SUCCESS: "未发现明显问题",
    STATUS_ERROR: "待核实",
    STATUS_FAILED: "版本或机制不符",
    STATUS_UNTESTED: "未预检",
    MISSING: "无可用插件",
}

_PRESENCE_TTL = 20.0
_presence_cache: dict[tuple, tuple[float, list[str]]] = {}


def clear_cache() -> None:
    """插件扫描/卸载后清掉存在性缓存。"""
    _presence_cache.clear()


def short_version(text: str) -> str:
    """'4.5.11 LTS' -> '4.5'，用于紧凑的版本标识。"""
    nums = re.findall(r"\d+", str(text or ""))
    if len(nums) >= 2:
        return f"{int(nums[0])}.{int(nums[1])}"
    if nums:
        return str(int(nums[0]))
    return str(text or "")


def package_name(module: str) -> str:
    """把扩展模块名 bl_ext.<repo>.<pkg> 归一成 pkg，便于跨版本匹配。"""
    text = str(module or "")
    parts = text.split(".")
    if text.startswith("bl_ext.") and len(parts) >= 3:
        return parts[-1]
    return text


def _normcase(path: Path | str) -> str:
    try:
        return os.path.normcase(str(path.resolve()))
    except Exception:
        return os.path.normcase(str(path))


def _extra_roots(extra_dirs) -> list[tuple[Path, str]]:
    roots: list[tuple[Path, str]] = []
    for raw in extra_dirs or ():
        if not raw:
            continue
        path = Path(raw)
        try:
            if not path.exists():
                continue
            if path.name.lower() != "addons" and (path / "addons").is_dir():
                path = path / "addons"
        except Exception:
            continue
        roots.append((path, "共享插件目录"))
    return roots


def _legacy_roots(version: BlenderVersion, extra_dirs) -> list[tuple[Path, str]]:
    roots: list[tuple[Path, str]] = []
    if version.addons_dir:
        roots.append((Path(version.addons_dir), "版本插件目录"))
    for bundled in version.bundled_addons:
        if bundled and Path(bundled).exists():
            roots.append((Path(bundled), "Blender 内置目录"))
    roots.extend(_extra_roots(extra_dirs))
    result: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for path, label in roots:
        key = _normcase(path)
        if key in seen:
            continue
        seen.add(key)
        result.append((path, label))
    return result


def _extension_roots(version: BlenderVersion) -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for module, directory in (version.repo_dirs or {}).items():
        path = Path(directory)
        if path.exists():
            roots.append((str(module), path))
            seen.add(_normcase(path))
    # 默认用户扩展目录始终参与检测，避免仓库信息缺失时漏掉 C 盘的 user_default
    if version.extensions_dir:
        path = Path(version.extensions_dir)
        if path.exists() and _normcase(path) not in seen:
            roots.append(("user_default", path))
    return roots


def _append(paths: list[str], seen: set[str], path: Path) -> None:
    try:
        if not path.exists():
            return
        if path.is_dir():
            if not (path / "__init__.py").exists() and not (path / "blender_manifest.toml").exists():
                return
        key = _normcase(path)
        if key in seen:
            return
        seen.add(key)
        paths.append(str(path))
    except Exception:
        return


def _locate_uncached(addon: AddonInfo, version: BlenderVersion, extra_dirs) -> list[str]:
    package = package_name(addon.module)
    names = [addon.module]
    paths: list[str] = []
    seen: set[str] = set()

    # 扩展仓库（新版 Extensions 机制）
    repo = ""
    parts = str(addon.module).split(".")
    if addon.module.startswith("bl_ext.") and len(parts) >= 3:
        repo = parts[1]
    for repo_module, directory in _extension_roots(version):
        if repo_module != repo:
            continue
        _append(paths, seen, Path(directory) / package)

    # 传统 addons 目录 / 单文件插件 / 共享目录
    if repo:
        return paths
    for root, _label in _legacy_roots(version, extra_dirs):
        for name in names:
            _append(paths, seen, root / name)
        for name in {addon.module, package}:
            _append(paths, seen, root / f"{name}.py")
    return paths


def locate_addon(addon: AddonInfo, version: BlenderVersion, extra_dirs=()) -> list[str]:
    """返回该插件在指定版本中可见的安装路径；空列表表示未安装。

    使用短 TTL 缓存：插件管理页每行都要检查所有版本，没有缓存时会在网络盘/慢盘上
    产生大量 stat 调用。
    """
    key = (str(version.exe).lower(), addon.module, addon.kind,
           tuple(sorted(str(x).lower() for x in (extra_dirs or ()))))
    now = time.time()
    hit = _presence_cache.get(key)
    if hit and now - hit[0] < _PRESENCE_TTL:
        return list(hit[1])
    paths = _locate_uncached(addon, version, extra_dirs)
    _presence_cache[key] = (now, paths)
    return list(paths)


@dataclass
class VersionCell:
    version: BlenderVersion
    short: str
    installed: bool
    paths: list[str] = field(default_factory=list)
    test: TestResult | None = None
    api: dict | None = None
    mode: str = "latest"
    shared: bool = False

    @property
    def show_api(self):
        return self.mode == "api" or (
            self.mode == "latest" and self.api is not None and
            (not self.test or self.api["time"] >= self.test.tested_at))

    @property
    def status(self) -> str:
        if not self.installed:
            return MISSING
        if self.show_api:
            return self.api["status"] if self.api else STATUS_UNTESTED
        if self.test is None:
            return STATUS_UNTESTED
        if self.test.status in (STATUS_SUCCESS, STATUS_ERROR, STATUS_FAILED):
            return self.test.status
        return STATUS_ERROR

    @property
    def color(self) -> str:
        return CHIP_COLORS.get(self.status, CHIP_COLORS[MISSING])

    @property
    def status_label(self) -> str:
        if self.show_api:
            return "API 预检 · " + API_LABELS[self.status]
        return CHIP_LABELS.get(self.status, self.status)

    @property
    def chip_text(self) -> str:
        """标识上显示的文字就是 Blender 主次版本号，例如 3.0 / 4.0 / 5.0。"""
        return self.short

    @property
    def matrix_text(self) -> str:
        if not self.installed:
            return "—"
        return self.short

    def tooltip(self) -> str:
        lines = [f"Blender {self.version.version}（{self.short}）"]
        if not self.installed:
            lines.append("未找到该版本可用的插件文件")
            return "\n".join(lines)
        if self.paths:
            lines.append(("共享目录（未安装到此版本）：" if self.shared else "安装位置：")
                         + "；".join(self.paths[:3]))
            if len(self.paths) > 3:
                lines.append(f"（另有 {len(self.paths) - 3} 处）")
        if self.show_api:
            lines.append(self.status_label)
            if self.api:
                lines.append("预检时间：" + format_time(self.api["time"]))
                lines.append(self.api["note"])
                lines.append("仅静态检查，未验证实际加载。")
            if self.test:
                lines.append("后台实测：" + self.test.status_label)
        elif self.test is None:
            lines.append("尚未进行后台实测")
        else:
            lines.append("后台实测：" + self.test.status_label)
            if self.test.cleanup_warning:
                lines.append("收尾警告：" + self.test.cleanup_warning)
            lines.append(f"检测时间：{format_time(self.test.tested_at)}")
            if self.test.message:
                lines.append(f"说明：{self.test.message}")
            if self.test.stale and self.test.stale_reason:
                lines.append(f"失效原因：{self.test.stale_reason}")
            lines.append("点击查看完整测试日志")
        return "\n".join(lines)


def test_index(store, versions):
    """同一版本号下有多套 Blender 时，按程序路径区分。"""
    index = {}
    for t in sorted(store.tests, key=lambda t: t.tested_at):
        index[os.path.normcase(t.exe), t.blender_version, t.module] = t
    return index


def _cell(v, addon, paths, index, results, mode, *, exact=False):
    test = index.get((os.path.normcase(v.exe), v.version, addon.module))
    if test is None:
        test = index.get(("", v.version, addon.module))
    api = None
    if paths:
        path = paths[0]
        if test and test.addon_path and os.path.normcase(test.addon_path) != os.path.normcase(path):
            test = None
        api = results.get(preview_key(v, addon.module, path))
        if not (isinstance(api, dict) and api.get("status") in STATUS_COLORS and
                isinstance(api.get("time"), (int, float)) and isinstance(api.get("note"), str)):
            api = None
        if api and (exact or os.path.normcase(path) == os.path.normcase(addon.path)):
            if addon.fingerprint and api.get("fingerprint") != addon.fingerprint:
                api = None
    return VersionCell(v, short_version(v.version), bool(paths), paths,
                       test if paths else None, api, mode, bool(addon.extra.get("shared_only")))


def build_cells(addon, versions, extra_dirs, index=None, store=None, results=None):
    if index is None:
        index = test_index(store, versions)
    if results is None:
        results = store.api_results if store is not None else {}
    return [_cell(v, addon, locate_addon(addon, v, extra_dirs), index, results, "latest")
            for v in versions]


def build_matrix(addons, versions, extra_dirs, store):
    index = test_index(store, versions)
    results = store.api_results
    return {a.module: build_cells(a, versions, extra_dirs, index, results=results) for a in addons}


def catalog_matrix(addons, versions, catalog, store, mode):
    """复用各版本扫描结果，切换检测方式时不遍历磁盘。"""
    index = test_index(store, versions)
    results = store.api_results
    matrix = {}
    for addon in addons:
        cells = []
        for v in versions:
            target = catalog.get(v.exe.lower(), {}).get(addon.module)
            cells.append(_cell(v, target or addon, [target.path] if target else [],
                               index, results, mode, exact=True))
        matrix[addon.module] = cells
    return matrix


def summarize_cells(cells: list[VersionCell]) -> str:
    """一行文字汇总，供详情对话框使用；未安装的版本不列出。"""
    if not cells:
        return "—"
    visible = [cell for cell in cells if cell.installed]
    if not visible:
        return "未在任何已登记版本中检测到安装"
    return "；".join(f"Blender {cell.short}：{cell.status_label}" for cell in visible)
