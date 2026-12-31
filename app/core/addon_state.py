"""插件启用状态：实时（运行中实例）+ 已保存（userpref.blend）双通道。

状态来源优先级
--------------
1. 所选版本的 Blender 正在运行，且实时桥接查询成功 → 实时状态（最可信，
   用户在 Blender 里刚点的启用/禁用，即使没保存偏好也能立刻反映）；
2. 正在运行但实时查询失败 → “实时连接失败”，**不拿旧的保存状态冒充实时**；
3. Blender 未运行 → 读该版本自己的 userpref.blend（已保存状态）；
4. 偏好文件缺失、损坏、压缩或无法解析 → “状态未知”，绝不猜成已启用/已禁用。

六种显示标签
------------
实时已启用 / 实时已禁用 / 已保存启用 / 已保存禁用 / 状态未知 / 实时连接失败
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from app.core import live_bridge, prefs_state
from app.models import BlenderVersion

MODE_LIVE = "live"
MODE_SAVED = "saved"
MODE_UNKNOWN = "unknown"
MODE_LIVE_FAILED = "live_failed"

LABEL_LIVE_ON = "实时已启用"
LABEL_LIVE_OFF = "实时已禁用"
LABEL_SAVED_ON = "已保存启用"
LABEL_SAVED_OFF = "已保存禁用"
LABEL_UNKNOWN = "状态未知"
LABEL_LIVE_FAILED = "实时连接失败"

COLOR_LIVE_ON = "#3ecf8e"
COLOR_LIVE_OFF = "#93a4bb"
COLOR_SAVED_ON = "#5aa9d6"
COLOR_SAVED_OFF = "#7c8ba1"
COLOR_UNKNOWN = "#f2c14e"
COLOR_LIVE_FAILED = "#ff8f6b"

MODE_LABELS = {
    MODE_LIVE: "实时（读取运行中的 Blender）",
    MODE_SAVED: "已保存偏好（userpref.blend）",
    MODE_UNKNOWN: "状态未知",
    MODE_LIVE_FAILED: "实时连接失败",
}


@dataclass
class AddonState:
    mode: str = MODE_UNKNOWN
    enabled: dict[str, bool] = field(default_factory=dict)
    running: bool = False
    note: str = ""
    prefs_path: str = ""
    mtime: float = 0.0
    size: int = 0
    instance: dict = field(default_factory=dict)
    live_error: str = ""
    source_note: str = ""

    # ---- 兼容旧接口 ----
    @property
    def status(self) -> str:
        return "ok" if self.mode in (MODE_LIVE, MODE_SAVED) else "unknown"

    def is_enabled(self, module: str) -> bool | None:
        if self.mode not in (MODE_LIVE, MODE_SAVED):
            return None
        return bool(self.enabled.get(module))

    # ---- 新的展示接口 ----
    @property
    def is_live(self) -> bool:
        return self.mode == MODE_LIVE

    def label(self, module: str) -> str:
        if self.mode == MODE_LIVE:
            value = self.enabled.get(module)
            return LABEL_LIVE_ON if value else LABEL_LIVE_OFF
        if self.mode == MODE_SAVED:
            value = self.enabled.get(module)
            return LABEL_SAVED_ON if value else LABEL_SAVED_OFF
        if self.mode == MODE_LIVE_FAILED:
            return LABEL_LIVE_FAILED
        return LABEL_UNKNOWN

    def color(self, module: str) -> str:
        if self.mode == MODE_LIVE:
            return COLOR_LIVE_ON if self.enabled.get(module) else COLOR_LIVE_OFF
        if self.mode == MODE_SAVED:
            return COLOR_SAVED_ON if self.enabled.get(module) else COLOR_SAVED_OFF
        if self.mode == MODE_LIVE_FAILED:
            return COLOR_LIVE_FAILED
        return COLOR_UNKNOWN

    def tooltip(self, module: str) -> str:
        if self.mode == MODE_LIVE:
            info = self.instance or {}
            return (f"实时已{'启用' if self.enabled.get(module) else '禁用'}："
                    f"来自正在运行的 Blender {info.get('version', '')}（PID {info.get('pid', '?')}）\n"
                    "此状态直接读自运行中的 Blender 内存，未保存偏好也能反映。")
        if self.mode == MODE_SAVED:
            return f"已保存状态：{self.prefs_path or '（未找到 userpref.blend）'}"
        if self.mode == MODE_LIVE_FAILED:
            return ("实时连接失败：" + self.live_error +
                    "\n为避免误导，这里不显示旧的保存状态。可关闭 Blender 后再刷新查看已保存状态。")
        return self.note or "无法确定启用状态"

    def source_text(self) -> str:
        if self.mode == MODE_LIVE:
            info = self.instance or {}
            return f"实时状态 · Blender {info.get('version', '')} 运行中（PID {info.get('pid', '?')}）"
        if self.mode == MODE_SAVED:
            return f"已保存状态 · 偏好文件 {self.prefs_path}" if self.prefs_path else "已保存状态"
        if self.mode == MODE_LIVE_FAILED:
            return "实时连接失败 · " + (self.live_error or "无法连接运行中的 Blender")
        return "状态未知 · " + (self.note or "偏好文件不可用")


def _from_saved(saved: prefs_state.EnabledState, running: bool = False,
                note: str = "", mode: str | None = None) -> AddonState:
    if saved.status == prefs_state.OK:
        return AddonState(mode=mode or MODE_SAVED, enabled=dict(saved.enabled), running=running,
                          note=note, prefs_path=saved.prefs_path, mtime=saved.mtime, size=saved.size)
    return AddonState(mode=MODE_UNKNOWN, enabled={}, running=running,
                      note=saved.note or note, prefs_path=saved.prefs_path,
                      mtime=saved.mtime, size=saved.size)


def read_state(version: BlenderVersion, modules: Iterable[str],
               saved_cache: dict | None = None, use_live: bool = True) -> AddonState:
    modules = list(modules)
    if use_live and live_bridge.is_running(version):
        reply = live_bridge.query(version)
        if reply.get("ok"):
            live_modules = reply.get("modules") or set()
            state = AddonState(
                mode=MODE_LIVE,
                enabled={m: (m in live_modules) for m in modules},
                running=True,
                instance=dict(reply.get("instance") or {}),
                note="",
            )
            live_bridge.prune_stale()
            return state
        if saved_cache is not None:
            saved = prefs_state.cached_read_enabled(version, modules, saved_cache)
        else:
            saved = prefs_state.read_enabled(version, modules)
        return AddonState(
            mode=MODE_LIVE_FAILED,
            enabled={},
            running=True,
            live_error=str(reply.get("error") or "无法连接运行中的 Blender"),
            note="Blender 正在运行，但实时状态读取失败",
            prefs_path=saved.prefs_path,
            mtime=saved.mtime,
            size=saved.size,
        )
    if saved_cache is not None:
        saved = prefs_state.cached_read_enabled(version, modules, saved_cache)
    else:
        saved = prefs_state.read_enabled(version, modules)
    return _from_saved(saved)


def summarize(addons, state: AddonState) -> tuple[int, int, int]:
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
