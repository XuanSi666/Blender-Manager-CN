"""Blender 管家 2.0 主题适配层验证（离屏，不启动 Blender）。

覆盖：
- 原有 12 个个性化参数键、默认值与类型保持不变；
- 旧版 manager.json（缺少 2.0 新增字段）可直接读取，不被重置；
- 原参数 → 设计令牌映射正确；
- 生成的 QSS 中透明度、圆角、边框高光继续生效；
- 保存设置后重启仍能读取，且主题即时更新；
- 未引入 / 混用第三方 Qt 主题框架；
- 全部页面仍可构建，控件样式规则存在。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DATA = ROOT / "tools" / "v200_data"
if DATA.exists():
    shutil.rmtree(DATA, ignore_errors=True)
(DATA / "BlenderManagerCN").mkdir(parents=True, exist_ok=True)
os.environ["APPDATA"] = str(DATA)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

LEGACY_SETTINGS = {
    "theme": "glass",
    "liquid_glass": True,
    "glass_opacity": 61,
    "card_opacity": 47,
    "version_popup_opacity": 83,
    "edge_highlight": 67,
    "card_radius": 17,
    "input_radius": 6,
    "dropdown_radius": 13,
    "border_opacity": 42,
    "custom_bg": "#101c2c",
    "custom_border": "#7fb6ff",
    "version_chip_radius": 11,
    "wallpaper_path": "C:\\wallpapers\\space.mp4",
    "app_icon_path": "C:\\icons\\blender.ico",
}
MANAGER = DATA / "BlenderManagerCN" / "manager.json"
MANAGER.write_text(json.dumps({
    "schema_version": 1,
    "versions": [],
    "tests": [],
    "backups": [],
    "settings": LEGACY_SETTINGS,
}, ensure_ascii=False, indent=2), "utf-8")

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f" :: {detail}" if detail else ""))


def main() -> int:
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton

    from app.config import APP_VERSION, DEFAULT_SETTINGS, GITHUB_URL
    from app.core.update_check import version_tuple
    from app.ui.main_window import MainWindow
    from app.ui.pages.overview import MarqueeLabel
    from app.ui.theme import BASE, build_tokens, stylesheet

    app = QApplication.instance() or QApplication([])

    expected = {
        "glass_opacity": (72, int),
        "card_opacity": (55, int),
        "version_popup_opacity": (88, int),
        "edge_highlight": (60, int),
        "card_radius": (12, int),
        "input_radius": (8, int),
        "dropdown_radius": (10, int),
        "border_opacity": (55, int),
        "custom_bg": ("", str),
        "custom_border": ("", str),
        "liquid_glass": (True, bool),
        "version_chip_radius": (8, int),
    }
    for key, (value, kind) in expected.items():
        current = DEFAULT_SETTINGS.get(key)
        check(current == value and isinstance(current, kind),
              f"默认参数保持不变：{key}", f"{current!r} ({type(current).__name__})")

    t = build_tokens(BASE["glass"], 40, True, "#102030", "#abcdef",
                     70, 80, 20, 16, 4, 90, 60, 12)
    check(t.glass_alpha == 0.4 and t.card_alpha == 0.7, "玻璃 / 卡片不透明度映射",
          f"{t.glass_alpha}/{t.card_alpha}")
    check(t.card_radius == 20 and t.input_radius == 16 and t.dropdown_radius == 4,
          "卡片 / 输入 / 下拉圆角映射", f"{t.card_radius}/{t.input_radius}/{t.dropdown_radius}")
    check(t.button_radius == 12 and t.chip_radius == 12, "按钮 / 版本卡片圆角映射",
          f"{t.button_radius}/{t.chip_radius}")
    check(t.popup_alpha == 0.6 and abs(t.highlight_alpha - 0.64) < 0.001,
          "弹层透明度 / 边缘高光映射", f"{t.popup_alpha}/{t.highlight_alpha}")

    qss_custom = stylesheet("glass", 40, True, "#102030", "#abcdef",
                            70, 80, 20, 16, 4, 90, 60, 12)
    check("border-radius:20px" in qss_custom, "QSS 使用卡片圆角 20px")
    check("border-radius:16px" in qss_custom, "QSS 使用输入圆角 16px")
    check("rgba(171,205,239" in qss_custom, "QSS 使用自定义边框色")
    check("v200_check_on.png" in qss_custom, "QSS 使用自绘复选框状态图")
    check("border-radius:4px" in qss_custom, "QSS 使用下拉圆角 4px")

    qss_low = stylesheet("glass", 72, True, None, None, 55, 60, 12, 8, 10, 55, 30)
    qss_high = stylesheet("glass", 72, True, None, None, 55, 60, 12, 8, 10, 55, 100)
    check(qss_low != qss_high, "弹层透明度参数影响弹层样式")

    qss_solid = stylesheet("glass", 72, False, None, None, 55, 60, 12, 8, 10, 55)
    sidebar_rule = qss_solid.split("#sidebar {", 1)[1].split("}", 1)[0]
    check("qlineargradient" not in sidebar_rule, "关闭玻璃效果时侧栏保持纯色")
    check("border:1px solid" in sidebar_rule, "关闭玻璃效果仍保留边框")

    window = MainWindow()
    window.resize(1200, 760)
    window.show()
    app.processEvents()
    settings = window.store.settings
    preserved = all(settings.get(key) == value for key, value in LEGACY_SETTINGS.items())
    check(preserved, "旧 manager.json 参数全部原样读取",
          ", ".join(f"{k}={settings.get(k)!r}" for k in LEGACY_SETTINGS))
    check(window.windowTitle().endswith(f"V{APP_VERSION}") and APP_VERSION == "1.0",
          "版本号改为 1.0", window.windowTitle())

    applied = app.styleSheet()
    check("border-radius:17px" in applied and "rgba(127,182,255" in applied,
          "启动后旧配置即时用于 QSS", "card_radius=17 / custom_border=#7fb6ff")
    check("QListView#comboPopupView" in applied and "QFrame#comboPopup" in applied,
          "下拉弹层保持玻璃背景规则，无黑底容器")
    check("v200_radio_on.png" in applied and "QToolBar QToolButton" in applied,
          "复选框 / 单选框 / 工具栏等普通控件已统一覆盖")

    loaded_modules = " ".join(sys.modules).lower()
    check(all(token not in loaded_modules for token in ("qt_material", "qtshadcn", "qfluentwidgets")),
          "未加载或混用第三方 Qt 主题框架")

    # 首页常驻标签描述：仅选中的标签滚动，其余保持静止
    window.switch_page(0)
    app.processEvents()
    overview = window.pages[0]
    active_tab = overview.tabs[overview._active_index]
    others = [tab for index, tab in enumerate(overview.tabs)
              if index != overview._active_index]
    check(isinstance(active_tab.subtitle, MarqueeLabel),
          "常驻标签描述使用跑马灯控件")
    check(active_tab.subtitle._timer.isActive(), "选中标签描述启用滚动")
    check(all(not tab.subtitle._timer.isActive() for tab in others),
          "未选中标签描述保持静止")
    active_tab.subtitle._hold = 0
    before = active_tab.subtitle._offset
    for _ in range(5):
        active_tab.subtitle._tick()
    check(active_tab.subtitle._offset < before, "描述文字从右向左滚动",
          f"offset {before} -> {active_tab.subtitle._offset}")
    check(all(tab.subtitle._offset == 0 for tab in others),
          "未选中标签描述不移动")
    clipped = [tab.summary.text() for tab in overview.tabs
               if tab.summary.width() + 1 < tab.summary.sizeHint().width()]
    check(not clipped, "标签右下角摘要完整显示", " / ".join(clipped) or "全部完整")
    check(all(isinstance(tab.title, MarqueeLabel) for tab in overview.tabs),
          "常驻标签名称使用跑马灯控件")
    check(overview.slots[-1]["module"] == "about",
          "最后一个标签默认关于软件", overview.slots[-1]["module"])
    overview._select_tab(len(overview.tabs) - 1)
    app.processEvents()
    home_about = [label.text() for label in overview.detail_card.findChildren(QLabel)]
    check(any(GITHUB_URL in text for text in home_about),
          "首页关于卡片显示 GitHub 地址")
    check(overview.home_update_button.text() == "检查更新",
          "首页关于卡片有检查更新按钮")
    check(not any("打开设置中心" in button.text()
                  for button in overview.detail_card.findChildren(QPushButton)),
          "首页关于卡片不再显示打开设置中心按钮")
    overview._open_related(overview.detail_card)
    app.processEvents()
    check(window.stack.currentIndex() == 6, "关于面板右上角跳转到设置中心")
    window.switch_page(0)
    app.processEvents()

    # 备份页首次进入：先显示页面，数据延后加载
    backup_page = window.pages[5]
    window.switch_page(5)
    check(backup_page._shown_once, "备份页首次显示立即响应")
    time.sleep(0.2)
    app.processEvents()
    check(backup_page._backup_key is not None, "备份页数据延后加载完成")
    check(backup_page.backup_table.columnCount() == 7, "备份页表格初始化完整")

    # 卡片列表透明度：统一控制全软件卡片，右侧预览同步
    settings_page = window.pages[6]
    settings_page.load()
    settings_page.show_detail("theme")
    app.processEvents()
    labels = [label.text() for label in settings_page.findChildren(QLabel)]
    check("卡片列表透明度" in labels, "主题设置显示卡片列表透明度")
    check("版本卡片列表透明度" not in labels,
          "旧“版本卡片列表透明度”项已移除")
    check(settings_page.card_opacity.value() == LEGACY_SETTINGS["card_opacity"],
          "卡片列表透明度读取已保存的卡片透明度",
          f"slider={settings_page.card_opacity.value()}")
    settings_page.card_opacity.setValue(25)
    app.processEvents()
    check("rgba(35,52,75,0.250)" in settings_page.card_preview.styleSheet(),
          "右侧预览卡片同步卡片透明度")

    # 关于软件：GitHub 地址、开源声明与手动更新检查
    check("about" in settings_page._cards, "设置中心有关于软件卡片")
    settings_page.show_detail("about")
    app.processEvents()
    check(not settings_page._groups["about"].isHidden(), "关于软件分组可打开")
    about_texts = [label.text() for label in settings_page.findChildren(QLabel)]
    check(any(GITHUB_URL in text for text in about_texts),
          "关于卡片显示 GitHub 地址", GITHUB_URL)
    check(any("禁止任何形式的商业行为" in text for text in about_texts),
          "关于卡片写明禁止商业行为")
    check(version_tuple("v2.1") > version_tuple(APP_VERSION),
          "版本号比较可识别新版本")
    settings_page._update_checked({"ok": True, "tag": "v9.9",
                                   "url": GITHUB_URL + "/releases/tag/v9.9",
                                   "newer": True, "message": ""})
    check("v9.9" in settings_page.update_status.text(), "检查到新版本时显示提示")
    check(settings_page.update_status.openExternalLinks(),
          "更新提示可点击跳转 GitHub")
    check("发现新版本" in settings_page._cards["about"].status_label.text(),
          "关于卡片摘要提示新版本")

    window.store.update_settings({"card_radius": 21, "version_popup_opacity": 95})
    window.ctx.settingsChanged.emit()
    app.processEvents()
    check(window.store.settings["card_radius"] == 21,
          "个性化参数保存后写入 manager.json")
    check("border-radius:21px" in app.styleSheet(), "保存后主题即时刷新")
    window.close()

    second = MainWindow()
    second.show()
    app.processEvents()
    check(second.store.settings.get("card_radius") == 21
          and second.store.settings.get("version_popup_opacity") == 95,
          "重启后读取到已保存的参数")
    check(second.store.settings.get("wallpaper_path") == LEGACY_SETTINGS["wallpaper_path"]
          and second.store.settings.get("app_icon_path") == LEGACY_SETTINGS["app_icon_path"],
          "壁纸与软件图标设置未丢失")
    second.close()

    total = len(results)
    passed = sum(1 for ok, _, _ in results if ok)
    print(f"\n{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())