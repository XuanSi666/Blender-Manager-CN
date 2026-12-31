"""应用上下文：共享数据仓库、当前版本、扫描缓存与全局刷新信号。"""
from __future__ import annotations

import time

from PySide6.QtCore import QObject, Signal

from app.config import common_shared_addon_dirs
from app.core import addon_scan, addon_state, live_bridge, prefs_state, version_matrix
from app.core.compat import effective_test
from app.models import AddonInfo, BlenderVersion, TestResult, version_key
from app.services.database import Store


class AppContext(QObject):
    versionsChanged = Signal()
    # 版本启动后使用次数 / 最近使用时间变化，用于刷新版本卡片栏排序
    versionUsageChanged = Signal()
    addonsChanged = Signal()
    testsChanged = Signal()
    settingsChanged = Signal()
    statusMessage = Signal(str)

    def __init__(self, store: Store):
        super().__init__()
        self.store = store
        # 启动时默认选中使用频率最高的版本，而不是上次临时选择的版本
        self.current_version_exe: str = ""
        self._addons_cache: dict[str, tuple[float, list[AddonInfo]]] = {}
        self._enabled_cache: dict[str, tuple[tuple[float, int], prefs_state.EnabledState]] = {}
        # 多版本矩阵缓存：插件页与多版本检测页共用，避免两个页面各算一遍
        self._matrix_cache: dict[tuple, tuple[float, dict]] = {}
        self._matrix_ttl = 90.0
        self.scans = {}
        self._epoch = 0

    # ---------- 版本 ----------
    def versions(self) -> list[BlenderVersion]:
        return self.store.versions

    def usage_map(self) -> dict[str, dict]:
        """版本使用统计：键为 exe 小写路径，值为 {count, last_used}。"""
        raw = self.store.settings.get("version_usage", {})
        if not isinstance(raw, dict):
            return {}
        result: dict[str, dict] = {}
        for key, value in raw.items():
            if isinstance(value, dict):
                result[str(key).lower()] = dict(value)
        return result

    def record_version_use(self, exe: str) -> None:
        """记录一次启动：累加使用次数并更新最近使用时间。"""
        exe = str(exe or "")
        if not exe:
            return
        key = exe.lower()
        usage = self.usage_map()
        entry = dict(usage.get(key) or {})
        try:
            entry["count"] = int(entry.get("count", 0) or 0) + 1
        except (TypeError, ValueError):
            entry["count"] = 1
        entry["last_used"] = time.time()
        usage[key] = entry
        self.current_version_exe = exe
        try:
            self.store.update_settings({"version_usage": usage,
                                        "last_version_exe": exe})
        except Exception:
            pass
        self.versionUsageChanged.emit()

    def sorted_versions(self) -> list[BlenderVersion]:
        """按使用频率排序：启动次数多的在前，其次最近使用的在前。"""
        usage = self.usage_map()

        def sort_key(version: BlenderVersion) -> tuple:
            info = usage.get(version.exe.lower(), {})
            try:
                count = int(info.get("count", 0) or 0)
            except (TypeError, ValueError):
                count = 0
            try:
                last_used = float(info.get("last_used", 0) or 0)
            except (TypeError, ValueError):
                last_used = 0.0
            return (-count, -last_used, tuple(-n for n in version_key(version.version)))

        return sorted(self.versions(), key=sort_key)

    def current_version(self) -> BlenderVersion | None:
        if self.current_version_exe:
            for v in self.versions():
                if v.exe.lower() == self.current_version_exe.lower():
                    return v
        items = self.versions()
        if items:
            # 没有有效选择时默认使用启动次数最多的版本
            chosen = self.sorted_versions()[0]
            self.current_version_exe = chosen.exe
            try:
                self.store.update_settings({"last_version_exe": self.current_version_exe})
            except Exception:
                pass
            return chosen
        return None

    def set_current_version(self, exe: str) -> None:
        self.current_version_exe = exe or ""
        try:
            # 记住上次选择的版本，避免重启后默认跳到 4.5、看错版本状态。
            self.store.update_settings({"last_version_exe": self.current_version_exe})
        except Exception:
            pass
        self.addonsChanged.emit()

    # ---------- 插件 ----------
    def extra_dirs(self) -> list[str]:
        raw = self.store.settings.get("extra_addon_dirs", [])
        items = [str(x) for x in raw if x] if isinstance(raw, list) else []
        # 共享目录可用于预检和实测，插件管理按扫描标注过滤此来源。
        for path in common_shared_addon_dirs():
            if path not in items:
                items.append(path)
        return items

    def addons(self, version: BlenderVersion | None = None, force: bool = False) -> list[AddonInfo]:
        version = version or self.current_version()
        if version is None:
            return []
        key = version.exe.lower()
        cached = self._addons_cache.get(key)
        if cached and not force and time.time() - cached[0] < 20:
            return cached[1]
        items = addon_scan.scan_version(version, self.extra_dirs())
        self._addons_cache[key] = (time.time(), items)
        return items

    def request_addons(self, version):
        from app.workers.tasks import FunctionWorker
        key = version.exe.lower()
        if key in self.scans:
            return
        job = FunctionWorker(addon_scan.scan_version, version, self.extra_dirs())
        self.scans[key] = job
        job.scan_key = key
        job.epoch = self._epoch
        job.done.connect(self._scan_result)
        job.failed.connect(self._scan_failed)
        job.finished.connect(self._scan_end)
        job.start()

    def _scan_result(self, items):
        job = self.sender()
        if job.epoch == self._epoch:
            self._addons_cache[job.scan_key] = (time.time(), items)
            self._enabled_cache.pop(job.scan_key, None)
            self.addonsChanged.emit()

    def _scan_failed(self, message, trace):
        self.statusMessage.emit("扫描失败：" + message)

    def _scan_end(self):
        job = self.sender()
        self.scans.pop(job.scan_key, None)
        if job.epoch != self._epoch:
            self.addonsChanged.emit()
        job.deleteLater()

    def invalidate_addons(self, exe: str | None = None) -> None:
        self._epoch += 1
        if exe:
            self._addons_cache.pop(exe.lower(), None)
        else:
            self._addons_cache.clear()
        version_matrix.clear_cache()
        self._matrix_cache.clear()
        self.addonsChanged.emit()

    def cached_addons(self, version: BlenderVersion | None = None) -> list[AddonInfo] | None:
        """返回已扫描缓存；None 表示尚未扫描过。"""
        version = version or self.current_version()
        if version is None:
            return None
        hit = self._addons_cache.get(version.exe.lower())
        return hit[1] if hit else None

    def set_cached_addons(self, version: BlenderVersion, items: list[AddonInfo]) -> None:
        self._addons_cache[version.exe.lower()] = (time.time(), items)
        version_matrix.clear_cache()
        self._matrix_cache.clear()

    def invalidate_enabled(self, exe: str | None = None) -> None:
        if exe:
            self._enabled_cache.pop(exe.lower(), None)
        else:
            self._enabled_cache.clear()
        try:
            live_bridge.invalidate()
        except Exception:
            pass

    def enabled_state(self, version: BlenderVersion, addons: list[AddonInfo],
                      force: bool = False) -> addon_state.AddonState:
        """返回带来源标识的插件状态：实时优先，其次已保存偏好，最后状态未知。"""
        if force:
            self.invalidate_enabled(version.exe)
        modules = [a.module for a in addons]
        try:
            return addon_state.read_state(version, modules, self._enabled_cache)
        except Exception as exc:  # 状态读取绝不能把界面搞崩
            return addon_state.AddonState(
                mode=addon_state.MODE_UNKNOWN,
                note=f"读取启用状态失败：{exc}",
            )

    # ---------- 测试记录 ----------
    def latest_tests(self, version: BlenderVersion | None = None) -> dict[str, TestResult]:
        version = version or self.current_version()
        if version is None:
            return {}
        result: dict[str, TestResult] = {}
        for test in self.store.tests_for_version(version.version):
            if test.exe and test.exe.lower() != version.exe.lower():
                continue
            if test.module not in result:
                result[test.module] = test
        return result

    def test_for(self, addon: AddonInfo, version: BlenderVersion | None = None) -> TestResult | None:
        version = version or self.current_version()
        if version is None:
            return None
        test = self.store.latest_test(addon.module, version.version)
        return effective_test(test, addon, version)

    # ---------- 多版本安装检测 ----------
    def multi_version_cells(self, addon: AddonInfo) -> list[version_matrix.VersionCell]:
        """该插件在所有已登记版本中的安装情况与检测结果。"""
        return version_matrix.build_cells(
            addon, self.versions(), (), store=self.store)

    def multi_version_matrix(self, addons: list[AddonInfo]) -> dict[str, list[version_matrix.VersionCell]]:
        versions = self.versions()
        cached = {v.exe.lower(): self.cached_addons(v) for v in versions}
        if all(items is not None for items in cached.values()):
            catalog = {k: {a.module: a for a in addon_scan.installed_only(items)}
                       for k, items in cached.items()}
            return version_matrix.catalog_matrix(addons, versions, catalog, self.store, "latest")
        return version_matrix.build_matrix(addons, versions, (), self.store)

    def matrix_key(self, addons: list[AddonInfo]) -> tuple:
        """多版本矩阵的内容指纹：插件、版本、共享目录或测试记录变化时失效。"""
        return (
            # 排序后再比较，插件管理页（按拼音排序）与检测页（扫描顺序）可共用缓存
            tuple(sorted((a.module, a.kind, str(a.path), a.fingerprint) for a in addons)),
            tuple((v.exe.lower(), v.version) for v in self.versions()),
            tuple(id(self.cached_addons(v)) for v in self.versions()),
            self._epoch, self.store.test_revision,
        )

    def cached_matrix(self, key: tuple) -> dict | None:
        hit = self._matrix_cache.get(key)
        if hit and time.time() - hit[0] < self._matrix_ttl:
            return hit[1]
        return None

    def store_matrix(self, key: tuple, matrix: dict) -> None:
        if len(self._matrix_cache) >= 4:
            self._matrix_cache.pop(next(iter(self._matrix_cache)))
        self._matrix_cache[key] = (time.time(), matrix)


def summarize_enabled(addons: list[AddonInfo], state) -> tuple[int, int, int]:
    """返回 (已启用, 已禁用, 状态未知)。兼容旧的 EnabledState 与新的 AddonState。"""
    enabled = disabled = unknown = 0
    for addon in addons:
        value = state.is_enabled(addon.module)
        if value is None:
            unknown += 1
        elif value:
            enabled += 1
        else:
            disabled += 1
    return enabled, disabled, unknown
