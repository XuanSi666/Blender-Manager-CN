"""多版本安装检测：某插件安装在哪些 Blender 版本中，以及各版本的真实测试结果。

显示规则
--------
- 绿色：该版本中真实加载测试成功；
- 黄色：该版本中测试异常（超时 / Blender 未返回结果等）；
- 红色：该版本中加载失败；
- 灰色：该版本中检测到插件，但还没做过兼容性检测；
- 深灰：该版本中没有安装该插件。

只有“兼容性检测”（真实后台加载测试）产生过结果，插件管理里的版本标识才会变成
绿 / 黄 / 红；没有检测结果的版本一律显示灰色，避免把“扫描到文件”误当成“兼容”。

共享插件目录（例如 B:\\blender\\plugin\\addons）会被每个登记版本视作可用来源，
因此同一份插件会同时出现在多个版本的检测结果中。
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.models import (STATUS_COLORS, STATUS_ERROR, STATUS_FAILED, STATUS_LABELS,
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
    names = [addon.module] if addon.module.startswith("bl_ext.") else [addon.module, package]
    paths: list[str] = []
    seen: set[str] = set()

    # 扩展仓库（新版 Extensions 机制）
    repo = ""
    parts = str(addon.module).split(".")
    if addon.module.startswith("bl_ext.") and len(parts) >= 3:
        repo = parts[1]
    for repo_module, directory in _extension_roots(version):
        if repo and repo_module != repo:
            continue
        _append(paths, seen, Path(directory) / package)

    # 传统 addons 目录 / 单文件插件 / 共享目录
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

    @property
    def status(self) -> str:
        if not self.installed:
            return MISSING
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
        return CHIP_LABELS.get(self.status, self.status)

    @property
    def chip_text(self) -> str:
        """标识上显示的文字就是 Blender 主次版本号，例如 3.0 / 4.0 / 5.0。"""
        return self.short

    def tooltip(self) -> str:
        lines = [f"Blender {self.version.version}（{self.short}）"]
        if not self.installed:
            lines.append("未检测到该插件：该版本插件目录与共享插件目录中都没有它")
            return "\n".join(lines)
        if self.paths:
            lines.append("安装位置：" + "；".join(self.paths[:3]))
            if len(self.paths) > 3:
                lines.append(f"（另有 {len(self.paths) - 3} 处）")
        if self.test is None:
            lines.append("检测结果：尚未检测（灰色）")
            lines.append("请到“多版本检测”页发起真实后台加载测试")
        else:
            label = STATUS_LABELS.get(self.test.status, self.test.status)
            if self.test.stale:
                label += "（可能失效）"
            lines.append(f"检测结果：{label}")
            lines.append(f"检测时间：{format_time(self.test.tested_at)}")
            if self.test.message:
                lines.append(f"说明：{self.test.message}")
            if self.test.stale and self.test.stale_reason:
                lines.append(f"失效原因：{self.test.stale_reason}")
            lines.append("点击查看完整测试日志")
        return "\n".join(lines)


def test_index(store, versions: list[BlenderVersion]) -> dict[str, dict[str, dict[str, TestResult]]]:
    """按版本建立 {module: 最新测试, package: 最新测试} 索引，避免逐个插件反复遍历。"""
    index: dict[str, dict[str, dict[str, TestResult]]] = {}
    for version in versions:
        by_module: dict[str, TestResult] = {}
        by_package: dict[str, TestResult] = {}
        for test in store.tests_for_version(version.version):
            by_module.setdefault(test.module, test)
            by_package.setdefault(package_name(test.module), test)
        index[version.version] = {"module": by_module, "package": by_package}
    return index


def _lookup_test(index, version: BlenderVersion, addon: AddonInfo) -> TestResult | None:
    bucket = index.get(version.version) or {}
    found = (bucket.get("module") or {}).get(addon.module)
    if found is not None:
        return found
    return (bucket.get("package") or {}).get(package_name(addon.module))


def build_cells(addon: AddonInfo, versions: list[BlenderVersion], extra_dirs,
                index: dict | None = None, store=None) -> list[VersionCell]:
    if index is None:
        if store is None:
            raise ValueError("build_cells 需要 index 或 store")
        index = test_index(store, versions)
    cells: list[VersionCell] = []
    for version in versions:
        paths = locate_addon(addon, version, extra_dirs)
        cells.append(VersionCell(
            version=version,
            short=short_version(version.version),
            installed=bool(paths),
            paths=paths,
            test=_lookup_test(index, version, addon),
        ))
    return cells


def build_matrix(addons: list[AddonInfo], versions: list[BlenderVersion], extra_dirs,
                 store) -> dict[str, list[VersionCell]]:
    """一次性为当前列表里的所有插件生成多版本检测结果。"""
    index = test_index(store, versions)
    return {
        addon.module: build_cells(addon, versions, extra_dirs, index)
        for addon in addons
    }


def summarize_cells(cells: list[VersionCell]) -> str:
    """一行文字汇总，供详情对话框使用；未安装的版本不列出。"""
    if not cells:
        return "—"
    visible = [cell for cell in cells if cell.installed]
    if not visible:
        return "未在任何已登记版本中检测到安装"
    return "；".join(f"Blender {cell.short}：{cell.status_label}" for cell in visible)
