"""静态兼容性判断与测试结果有效性检查。

静态判断只读取插件声明的版本范围，不代表真实运行结果；
真实结论以兼容性测试页的后台加载测试为准。
"""
from __future__ import annotations

from app.models import BlenderVersion, AddonInfo, TestResult, version_key


def _cmp_tuple(text: str | None) -> tuple[int, ...] | None:
    if not text:
        return None
    key = version_key(text)
    return key if key and key != (0,) else None


def static_compat(addon: AddonInfo, version: BlenderVersion | None) -> tuple[str, str]:
    if version is None:
        return "未选择版本", "请在上方选择 Blender 版本"
    major, minor = version.major_minor
    if addon.kind == "extension" and (major, minor) < (4, 2):
        return "机制不支持", f"Blender {version.version} 没有 Extensions 系统，扩展插件无法安装或加载"
    if addon.kind == "legacy" and (major, minor) >= (4, 2):
        # 实测 Blender 4.5 / 5.2 仍可加载传统插件，但官方已标记弃用
        pass
    target = tuple(version.version_tuple[:2]) if version.version_tuple else (major, minor)
    low = _cmp_tuple(addon.blender_min)
    high = _cmp_tuple(addon.blender_max)
    if low and target < low[:2]:
        return "不兼容", f"插件声明要求 Blender ≥ {addon.blender_min}"
    if high and target > high[:2]:
        return "不兼容", f"插件声明最高支持 Blender {addon.blender_max}"
    if low or high:
        return "声明范围内", "依据插件自身声明判断，尚未进行真实加载测试"
    return "未知", "插件未提供可识别的 Blender 版本兼容声明"


def test_staleness(test: TestResult | None, addon: AddonInfo, version: BlenderVersion | None) -> tuple[bool, str]:
    if test is None:
        return False, ""
    if version is None:
        return False, ""
    if test.fingerprint and addon.fingerprint and test.fingerprint != addon.fingerprint:
        return True, "插件文件在测试后发生变化"
    if test.exe and version.exe and test.exe.lower() != version.exe.lower():
        return True, "该 Blender 安装路径已变更"
    return False, ""


def effective_test(test: TestResult | None, addon: AddonInfo, version: BlenderVersion | None) -> TestResult | None:
    if test is None:
        return None
    stale, reason = test_staleness(test, addon, version)
    if stale:
        test.stale = True
        test.stale_reason = reason
    return test
