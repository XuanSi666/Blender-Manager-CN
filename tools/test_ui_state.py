"""界面状态映射验证：把六种状态来源喂给插件页，检查表格标签与摘要文字。

不启动 Blender、不读假数据：只验证 UI 对 AddonState 的展示逻辑。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import addon_state  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((ok, name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f" :: {detail}" if detail else ""))


def main() -> int:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    page = next(p for p in window.pages if p.__class__.__name__ == "AddonsPage")
    version = window.ctx.current_version()
    if not version:
        print("没有登记的 Blender 版本，无法验证")
        return 2
    page._addons = window.ctx.addons(version) or []
    if len(page._addons) < 2:
        print("插件列表为空，无法验证")
        return 2
    first, second = page._addons[0].module, page._addons[1].module

    scenarios = [
        ("live", {first: True, second: False}, addon_state.LABEL_LIVE_ON, addon_state.LABEL_LIVE_OFF,
         "实时状态 · Blender {} 运行中".format(version.version)),
        ("saved", {first: True, second: False}, addon_state.LABEL_SAVED_ON, addon_state.LABEL_SAVED_OFF,
         "已保存状态"),
    ]
    for mode, enabled, expect_on, expect_off, expect_summary in scenarios:
        page._state = addon_state.AddonState(
            mode=mode, enabled=enabled, running=(mode == "live"),
            prefs_path=str(version.config_dir) + r"\userpref.blend", mtime=1796001862,
            instance={"pid": 1234, "version": version.version} if mode == "live" else {})
        page._render()
        text0 = page.table.item(0, 5).text() if page.table.item(0, 5) else ""
        text1 = page.table.item(1, 5).text() if page.table.item(1, 5) else ""
        check(text0 == expect_on, f"{mode} 状态列第一行 = {expect_on}", text0)
        check(text1 == expect_off, f"{mode} 状态列第二行 = {expect_off}", text1)
        check(expect_summary in page.summary.text(), f"{mode} 摘要标注来源", page.summary.text())
        check(page.table.cellWidget(0, 8) is not None, f"{mode} 操作按钮存在")

    page._state = addon_state.AddonState(mode=addon_state.MODE_LIVE_FAILED, running=True,
                                         live_error="Blender 正在运行，但没有连上实时桥接")
    page._render()
    text = page.table.item(0, 5).text()
    check(text == addon_state.LABEL_LIVE_FAILED, "实时连接失败标签", text)
    check("实时连接失败" in page.summary.text(), "实时连接失败写进摘要", page.summary.text())
    toggle = page.table.cellWidget(0, 8).findChildren(type(page.enable_button))[1]
    check(toggle.text() == "启用", "未知状态时按钮显示“启用”（不误判为已启用）", toggle.text())

    page._state = addon_state.AddonState(mode=addon_state.MODE_UNKNOWN, note="偏好文件为压缩格式，无法解析")
    page._render()
    check(page.table.item(0, 5).text() == addon_state.LABEL_UNKNOWN, "状态未知标签",
          page.table.item(0, 5).text())
    check("状态未知" in page.summary.text(), "状态未知写进摘要", page.summary.text())

    # 筛选：状态未知应包含“实时连接失败”，不应把它们算成已启用
    page.state_filter.setCurrentText("已启用")
    page._render()
    check(page.table.rowCount() == 0, "状态未知/连接失败不会被“已启用”筛选命中",
          f"行数 {page.table.rowCount()}")
    page.state_filter.setCurrentText("全部状态")
    page._render()

    window.close()
    window.deleteLater()
    app.processEvents()
    passed = sum(1 for ok, _, _ in results if ok)
    print(f"\n{passed}/{len(results)} 通过")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
