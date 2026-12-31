"""Blender 管家 1.7 版本卡片栏验证（离屏，不启动 Blender）。

覆盖：
- 版本卡片栏默认显示在首页，版本管理 / 设置中心隐藏；
- 按启动次数 → 最近使用时间排序；
- 选中卡片高亮；
- 上方 / 右侧 / 底部位置切换与启动按钮方位；
- 卡片超出时可横向滑动，右侧栏分页查看；
- 覆盖更新版本号后卡片同步刷新；
- 设置中心保存的位置能被主窗口读取。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
SMOKE_DATA = ROOT / "tools" / "v170_data"
if SMOKE_DATA.exists():
    shutil.rmtree(SMOKE_DATA, ignore_errors=True)
SMOKE_DATA.mkdir(parents=True, exist_ok=True)
os.environ["APPDATA"] = str(SMOKE_DATA)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f" :: {detail}" if detail else ""))


def main() -> int:
    from app.models import BlenderVersion
    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    temp = Path(tempfile.mkdtemp(prefix="bm_v170_"))
    window = MainWindow()
    window.resize(1360, 860)
    window.show()
    app.processEvents()

    # 12 个假版本，便于验证自适应数量
    exes = []
    for index in range(12):
        exe = temp / f"blender_{index}.exe"
        exe.write_text("", "utf-8")
        exes.append(str(exe))
        window.store.upsert_version(BlenderVersion(
            version=f"5.{index}.0 LTS", exe=str(exe), verified=True))
    window.ctx.versionsChanged.emit()
    app.processEvents()

    bar = window.version_bar
    check(len(bar._cards) == 12, "卡片数量与版本数一致", str(len(bar._cards)))

    # 默认位置与页面可见性
    check(bar.position == "top", "默认位置为上方", bar.position)
    card_top = bar._cards[0].mapTo(bar, QPoint(0, 0)).y()
    button_top = bar.launch_button.mapTo(bar, QPoint(0, 0)).y()
    check(abs(card_top - button_top) <= 2, "启动按钮与版本卡片上下对齐",
          f"card={card_top}, button={button_top}")
    metrics = bar.launch_button.fontMetrics()
    check(bar.launch_button.width() >= metrics.horizontalAdvance("启动 Blender") + 16,
          "启动按钮文字显示完整",
          f"width={bar.launch_button.width()}, text={metrics.horizontalAdvance('启动 Blender')}")
    window.switch_page(0)
    check(bar.isVisible(), "首页显示版本卡片栏")
    window.switch_page(1)
    check(not bar.isVisible(), "版本管理页隐藏版本卡片栏")
    window.switch_page(6)
    check(not bar.isVisible(), "设置中心隐藏版本卡片栏")
    window.switch_page(2)
    check(bar.isVisible(), "插件管理页显示版本卡片栏")

    # 排序：使用次数 > 最近使用
    base = 1_800_000_000
    usage = {
        exes[0].lower(): {"count": 2, "last_used": base + 500},
        exes[1].lower(): {"count": 7, "last_used": base + 100},
        exes[2].lower(): {"count": 7, "last_used": base + 900},
        exes[3].lower(): {"count": 1, "last_used": base + 999},
    }
    window.store.update_settings({"version_usage": usage})
    window.ctx.versionUsageChanged.emit()
    app.processEvents()
    order = [card._exe for card in bar._cards]
    check(order[0] == exes[2] and order[1] == exes[1],
          "按启动次数与最近使用时间排序", f"{Path(order[0]).name}, {Path(order[1]).name}")
    check(order.index(exes[3]) >= 3, "使用次数低的版本排在后面",
          f"index={order.index(exes[3])}")

    # 默认选中使用频率最高的版本（清空选择后回退）
    window.ctx.current_version_exe = ""
    current = window.ctx.current_version()
    check(current is not None and current.exe == exes[2],
          "打开软件默认选中经常使用的版本", current.version if current else "无")

    # 选中高亮
    window.ctx.set_current_version(exes[1])
    bar.refresh()
    app.processEvents()
    highlighted = [card for card in bar._cards
                   if card.property("selected") and card._exe == exes[1]]
    check(len(highlighted) == 1, "选中卡片高亮", str(len(highlighted)))

    # 覆盖更新版本号
    window.store.upsert_version(BlenderVersion(
        version="5.9.0 LTS", exe=exes[1], verified=True))
    window.ctx.versionsChanged.emit()
    app.processEvents()
    card = next(c for c in bar._cards if c._exe == exes[1])
    title = card.findChild(QLabel, "versionBarCardTitle")
    check(title is not None and title.text() == "5.9.0 LTS",
          "覆盖更新后卡片版本号同步", title.text() if title else "无")

    # 位置切换与启动按钮方位
    window.store.update_settings({"version_bar_position": "right"})
    window.ctx.settingsChanged.emit()
    app.processEvents()
    check(bar.position == "right" and 176 <= bar.width() <= 220,
          "右侧栏宽度随版本卡片自适应", f"{bar.position} / {bar.width()}")
    visible_right = sum(1 for card in bar._cards if not card.isHidden())
    check(bar._pager.isVisible() and 0 < visible_right < len(bar._cards),
          "右侧栏分页显示完整卡片", f"visible={visible_right}, 共 {len(bar._cards)}")
    bar._page_next.click()
    app.processEvents()
    check(bar._page_start > 0, "右侧栏可翻页查看剩余版本",
          f"page_start={bar._page_start}")
    visible_cards = [card for card in bar._cards if not card.isHidden()]
    check(max(card.height() for card in visible_cards) <= 132,
          "最后一页少量卡片不会被拉满整页",
          f"max_height={max(card.height() for card in visible_cards)}")
    check(min(card.mapTo(bar, QPoint(0, 0)).y() for card in visible_cards) <= 160,
          "最后一页少量卡片从上到下排列",
          f"top={min(card.mapTo(bar, QPoint(0, 0)).y() for card in visible_cards)}")
    check(abs(bar.launch_button.width() - (bar.width() - 20)) <= 2,
          "启动按钮宽度跟随版本卡片栏",
          f"button={bar.launch_button.width()}, bar={bar.width()}")
    launch_y = bar.launch_button.mapTo(bar, QPoint(0, 0)).y()
    scroll_bottom = bar._scroll.mapTo(bar, QPoint(0, bar._scroll.height())).y()
    check(launch_y >= scroll_bottom - 2, "右侧栏启动按钮在卡片下方",
          f"button_y={launch_y}, scroll_bottom={scroll_bottom}")
    first_card = bar._cards[0]
    detail_labels = first_card.findChildren(QLabel, "versionBarCardDetail")
    check(bool(detail_labels) and bool(detail_labels[0].text()),
          "右侧卡片版本号下方有补充信息",
          detail_labels[0].text() if detail_labels else "无")

    window.store.update_settings({"version_bar_position": "bottom"})
    window.ctx.settingsChanged.emit()
    app.processEvents()
    check(bar.position == "bottom" and bar.height() >= 96,
          "底部栏位置生效", f"{bar.position} / {bar.height()}")
    launch_x = bar.launch_button.mapTo(bar, QPoint(0, 0)).x()
    scroll_right = bar._scroll.mapTo(bar, QPoint(bar._scroll.width(), 0)).x()
    check(launch_x >= scroll_right - 2, "底部栏启动按钮在卡片右侧",
          f"button_x={launch_x}, scroll_right={scroll_right}")

    window.store.update_settings({"version_bar_position": "top"})
    window.ctx.settingsChanged.emit()
    app.processEvents()

    # 溢出卡片：改为滚动/滑动查看，不再隐藏
    window.resize(900, 640)
    app.processEvents()
    scroll_bar = bar._scroll.horizontalScrollBar()
    check(scroll_bar.maximum() > 0, "版本卡片超出时可横向滑动",
          f"max={scroll_bar.maximum()}")
    check(all(not card.isHidden() for card in bar._cards),
          "所有版本卡片都可滑动查看")
    window.resize(1800, 900)
    app.processEvents()

    # 首页数据卡片：点击上方标签，下方直接切换二级参数
    window.resize(1360, 860)
    window.switch_page(0)
    app.processEvents()
    home = window.pages[0]
    home._select_tab(1)
    app.processEvents()
    check(home.detail_card.module_key == home.slots[1]["module"],
          "首页点击标签下方直接显示对应参数",
          f"{home.detail_card.module_key} / {home.slots[1]['module']}")
    check(not hasattr(home, "launch_button"), "首页右下方启动卡片已移除")
    check(all(tab.gear_button.isVisible() for tab in home.tabs),
          "常驻标签右上角有配置齿轮")
    check(not home.detail_card.gear_button.isVisible(),
          "大面板不再显示配置齿轮")
    check(all(tab.summary.text() for tab in home.tabs),
          "常驻标签右侧数据保留",
          " / ".join(tab.summary.text() for tab in home.tabs))
    check(not home.detail_card.link_button.isHidden(),
          "大面板右上角有跳转设置按钮")

    # 版本列表：路径列改为“安装目录”，并保持固定最小宽度
    versions_page = window.pages[1]
    versions_header = versions_page.table.horizontalHeader()
    check(versions_page.table.horizontalHeaderItem(1).text() == "安装目录",
          "版本列表路径列标题为安装目录")
    check(versions_header.sectionSize(1) >= 150,
          "安装目录列缩小时保持固定宽度", str(versions_header.sectionSize(1)))

    # 备份列表：各列宽度足以完整显示标题
    backup_table = window.pages[5].backup_table
    backup_header = backup_table.horizontalHeader()
    labels = [backup_table.horizontalHeaderItem(i).text()
              for i in range(backup_table.columnCount())]
    narrow = [labels[i] for i in range(len(labels))
              if backup_header.sectionSize(i)
              < backup_table.fontMetrics().horizontalAdvance(labels[i]) + 6]
    check(not narrow, "备份列表各列标题完整显示", " / ".join(narrow) or "全部完整")

    # 插件列表随窗口自适应：优先补足被截断的类型与安装目录列
    window.switch_page(2)
    window.resize(1360, 860)
    app.processEvents()
    addons_page = window.pages[2]
    addon_header = addons_page.table.horizontalHeader()
    before_widths = {col: addon_header.sectionSize(col) for col in (1, 3, 7)}
    window.resize(1900, 900)
    app.processEvents()
    after_widths = {col: addon_header.sectionSize(col) for col in (1, 3, 7)}
    check(after_widths[7] > before_widths[7] and after_widths[3] >= before_widths[3],
          "拉宽窗口时安装目录优先扩展且文字列不变窄",
          f"{before_widths} -> {after_widths}")
    check(all(after_widths[col] >= before_widths[col] for col in before_widths),
          "拉宽窗口时各文字列不变窄", str(after_widths))
    window.resize(980, 700)
    app.processEvents()
    check(addons_page.table.horizontalScrollBar().maximum() > 0,
          "窗口过窄时保留最小列宽并横向滚动",
          f"max={addons_page.table.horizontalScrollBar().maximum()}")
    window.resize(1360, 860)
    app.processEvents()

    # 设置中心：版本栏位置并入常规设置
    window.store.update_settings({"version_bar_position": "right"})
    settings_page = window.pages[6]
    settings_page.load()
    settings_page.show_detail("general")
    app.processEvents()
    check(not settings_page._groups["versionbar"].isHidden(),
          "版本栏设置已并入常规设置")
    check(settings_page.version_bar_position.currentData() == "right",
          "设置中心显示已保存的位置",
          str(settings_page.version_bar_position.currentData()))

    # 启动记录（直接调用上下文，不真正启动 Blender）
    window.ctx.record_version_use(exes[5])
    recorded = window.ctx.usage_map().get(exes[5].lower(), {})
    check(int(recorded.get("count", 0) or 0) == 1,
          "启动记录写入使用次数", str(recorded.get("count")))
    check(bar._cards[0]._exe == exes[5] or window.ctx.current_version_exe == exes[5],
          "启动后使用统计生效", Path(bar._cards[0]._exe).name)

    window.close()
    shutil.rmtree(temp, ignore_errors=True)
    failed = [item for item in results if not item[0]]
    print(f"\n{len(results) - len(failed)}/{len(results)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())