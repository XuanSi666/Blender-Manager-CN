"""统一主题管理：唯一的深空玻璃主题。

主窗口使用 QPainter 绘制柔和环境光；控件采用半透明 QSS，
信息密集区和弹出列表保持较高不透明度以保证可读性。
"""
from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap, QPolygonF

BASE = {
    # 深空玻璃：本次视觉升级的主主题
    "glass": {
        "bg": "#0d1422", "sidebar": "#151f30", "line": "#26364c",
        "card": "#192638", "card_line": "#2c3f5a", "text": "#e8f0fa",
        "muted": "#8da2bc", "accent": "#55a9ff", "accent_soft": "rgba(85,169,255,0.18)",
        "accent_text": "#8fcbff", "input": "rgba(12,21,35,0.72)",
        "input_line": "rgba(255,255,255,0.14)", "table": "#111c2c",
        "table_alt": "#152236", "header": "#1a2940",
        "button": "rgba(85,169,255,0.16)", "button_line": "rgba(85,169,255,0.55)",
        "button_hover": "rgba(85,169,255,0.30)", "title": "#f2f7fe",
        "glass": "rgba(35,52,75,0.72)", "glass_line": "rgba(255,255,255,0.12)",
        "teal": "#42d6cf",
    },
}

# 软件只保留唯一主题：深空玻璃（Deep Space Glass）
THEME_LABELS = {
    "glass": "深空玻璃",
}

THEME_NOTES = {
    "glass": "深海军蓝底 + 蓝色环境光，侧边栏与顶栏半透明，表格保持近乎不透明以保证阅读清晰。",
}

DEFAULT_THEME = "glass"

# 深空玻璃设计令牌默认值：设置中心的可调节参数都从这里取默认。
GLASS_TOKENS = {
    "glass_opacity": 72,
    "card_opacity": 55,
    "edge_highlight": 60,
    "card_radius": 12,
    "input_radius": 8,
    "dropdown_radius": 10,
    "border_opacity": 55,
}

# 当前卡片圆角，供表格 / 列表的圆角裁剪过滤器读取（随主题设置实时更新）
CURRENT_CARD_RADIUS = 12
CURRENT_DROPDOWN_RADIUS = 10


def background_color(custom_bg: str | None) -> QColor:
    """主界面、预览与二级窗口共用底色，浅色自动压暗。"""
    rgb = _hex_to_rgb(custom_bg) if custom_bg else None
    if rgb is None:
        return QColor(BASE["glass"]["bg"])
    if _luminance(rgb) > 120:
        rgb = _mix(rgb, (0, 0, 0), 0.55)
    return QColor(*rgb)


def current_card_radius() -> int:
    return CURRENT_CARD_RADIUS


def current_dropdown_radius() -> int:
    return CURRENT_DROPDOWN_RADIUS


def _hex_to_rgb(value: str) -> tuple[int, int, int] | None:
    text = (value or "").strip().lstrip("#")
    if len(text) == 3:
        text = "".join(char * 2 for char in text)
    if len(text) != 6:
        return None
    try:
        return tuple(int(text[index:index + 2], 16) for index in (0, 2, 4))
    except ValueError:
        return None


def _mix(rgb: tuple[int, int, int], other: tuple[int, int, int], ratio: float) -> tuple[int, int, int]:
    return tuple(int(round(a + (b - a) * ratio)) for a, b in zip(rgb, other))


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def _luminance(rgb: tuple[int, int, int]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def _chevron_path() -> str:
    """生成下拉框用的小箭头图片（避免引入外部资源文件）。"""
    folder = Path(tempfile.gettempdir()) / "BlenderManagerCN"
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return ""
    target = folder / "combo_chevron.png"
    pixmap = QPixmap(28, 28)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor("#a9c9ea"))
    pen.setWidthF(2.6)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.drawPolyline([QPointF(9, 11), QPointF(14, 17), QPointF(19, 11)])
    painter.end()
    pixmap.save(str(target), "PNG")
    return target.as_posix()


def _spin_arrow_path(up: bool = True) -> str:
    """生成数量输入框上下按钮用的正三角 / 倒三角图片。"""
    folder = Path(tempfile.gettempdir()) / "BlenderManagerCN"
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return ""
    target = folder / ("spin_up.png" if up else "spin_down.png")
    pixmap = QPixmap(18, 12)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#a9c9ea"))
    if up:
        painter.drawPolygon(QPolygonF([QPointF(9, 2), QPointF(16, 10), QPointF(2, 10)]))
    else:
        painter.drawPolygon(QPolygonF([QPointF(9, 10), QPointF(16, 2), QPointF(2, 2)]))
    painter.end()
    pixmap.save(str(target), "PNG")
    return target.as_posix()


_INDICATOR_CACHE: dict[str, str] = {}


def _indicator_paths() -> dict[str, str]:
    """生成复选框 / 单选框的状态图片。

    原生 indicator 在深色半透明背景上会露出系统浅色底，这里统一自绘，
    保证不随 Windows 主题变化，也不依赖外部图标资源。
    """
    if _INDICATOR_CACHE:
        return _INDICATOR_CACHE
    folder = Path(tempfile.gettempdir()) / "BlenderManagerCN"
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return {}

    def make_check(name: str, fill: str, border: str, mark: str, partial: bool = False) -> str:
        image = QImage(36, 36, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(border), 2.4))
        painter.setBrush(QColor(fill))
        painter.drawRoundedRect(QRectF(3, 3, 30, 30), 7, 7)
        if mark:
            pen = QPen(QColor(mark), 3.4)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            painter.setPen(pen)
            if partial:
                painter.drawLine(QPointF(11, 18), QPointF(25, 18))
            else:
                painter.drawPolyline([QPointF(10, 18), QPointF(16, 24), QPointF(26, 12)])
        painter.end()
        target = folder / f"{name}.png"
        image.save(str(target), "PNG")
        return target.as_posix()

    def make_radio(name: str, border: str, dot: str) -> str:
        image = QImage(36, 36, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(border), 2.4))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QRectF(4, 4, 28, 28))
        if dot:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(dot))
            painter.drawEllipse(QRectF(11, 11, 14, 14))
        painter.end()
        target = folder / f"{name}.png"
        image.save(str(target), "PNG")
        return target.as_posix()

    _INDICATOR_CACHE.update({
        "check_off": make_check("v200_check_off", "rgba(10,18,30,235)", "#5f7d9e", ""),
        "check_on": make_check("v200_check_on", "rgba(60,139,218,255)", "#8fd0ff", "#f4faff"),
        "check_partial": make_check("v200_check_partial", "rgba(60,139,218,255)", "#8fd0ff", "#f4faff", True),
        "check_disabled": make_check("v200_check_disabled", "rgba(40,52,68,220)", "#3b4b5e", "#7d8fa6"),
        "radio_off": make_radio("v200_radio_off", "#5f7d9e", ""),
        "radio_on": make_radio("v200_radio_on", "#8fd0ff", "#6ab6f7"),
        "radio_disabled": make_radio("v200_radio_disabled", "#3b4b5e", "#56677c"),
    })
    return _INDICATOR_CACHE


@dataclass(frozen=True)
class ThemeTokens:
    """主题设计令牌：把原有 manager.json 参数映射为控件语义值。

    采用 Qt-Shadcn 的“设计令牌 → 组件语义”思路，同时保留 Qt-Material
    的分状态 QSS 结构；所有值仍然由原有参数计算，不引入第二套主题框架。
    """
    glass_alpha: float
    card_alpha: float
    border_alpha: float
    highlight_alpha: float
    popup_alpha: float
    chrome_alpha: float
    card_radius: int
    input_radius: int
    dropdown_radius: int
    button_radius: int
    chip_radius: int
    text: str
    muted: str
    title: str
    accent: str
    accent_text: str
    focus_ring: str
    hover_bg: str
    selected_bg: str
    selected_solid: str
    selected_border: str
    pressed_bg: str
    disabled_bg: str
    disabled_text: str
    input_hover_border: str
    selection_bg: str
    table_header_hover: str
    menu_top_alpha: float
    menu_bottom_alpha: float
    check_off: str
    check_on: str
    check_partial: str
    check_disabled: str
    radio_off: str
    radio_on: str
    radio_disabled: str
    surface_hex: str
    table_surface: str
    table_alternate: str
    table_header: str


def build_tokens(c: dict, opacity: int = 72, liquid: bool = True,
                 custom_bg: str | None = None, custom_border: str | None = None,
                 card_opacity: int = 55, edge_highlight: int = 60,
                 card_radius: int = 12, input_radius: int = 8,
                 dropdown_radius: int = 10, border_opacity: int = 55,
                 popup_opacity: int = 88, chip_radius: int = 8) -> ThemeTokens:
    """读取原参数并生成设计令牌，不修改、不重置任何设置。"""
    a = max(20, min(100, int(opacity))) / 100.0
    ca = max(0.08, min(1.0, int(card_opacity) / 100.0))
    eh = max(0.0, min(1.0, int(edge_highlight) / 100.0))
    ba = max(0.0, min(1.0, int(border_opacity) / 100.0))
    cr = max(0, min(24, int(card_radius)))
    ir = max(0, min(20, int(input_radius)))
    dr = max(0, min(20, int(dropdown_radius)))
    chip = max(0, min(24, int(chip_radius)))
    pop = max(20, min(100, int(popup_opacity))) / 100.0
    hi_a = round(0.88 * eh, 3) if liquid else 0.0
    chrome_a = max(0.12, min(0.42, 0.10 + 0.30 * a))

    def rgba(r: int, g: int, b: int, value: float) -> str:
        return f"rgba({r},{g},{b},{max(0.0, min(0.98, value)):.3f})"

    bg_rgb = _hex_to_rgb(custom_bg) if custom_bg else None
    if bg_rgb:
        bg_rgb = background_color(custom_bg).getRgb()[:3]
        panel_rgb = _mix(bg_rgb, (255, 255, 255), 0.11)
        table_rgb = _mix(bg_rgb, (0, 0, 0), 0.12)
        table_alt_rgb = _mix(bg_rgb, (0, 0, 0), 0.06)
        header_rgb = _mix(bg_rgb, (255, 255, 255), 0.14)
    else:
        bg_rgb = (13, 20, 34)
        panel_rgb = (35, 52, 75)
        table_rgb = (17, 28, 44)
        table_alt_rgb = (21, 34, 54)
        header_rgb = (26, 41, 64)
    accent_rgb = _hex_to_rgb(c.get("accent", "#55a9ff")) or (85, 169, 255)
    accent_light = _mix(accent_rgb, (255, 255, 255), 0.35)

    menu_top = max(0.55, min(0.98, 0.45 + 0.55 * pop))
    menu_bottom = max(0.52, min(0.97, menu_top - 0.04))
    table_alpha = max(0.12, min(0.58, ca * 0.62))
    table_alt_alpha = max(0.10, min(0.48, ca * 0.52))
    header_alpha = max(0.22, min(0.72, ca * 0.78))
    images = _indicator_paths()
    return ThemeTokens(
        glass_alpha=round(a, 3),
        card_alpha=round(ca, 3),
        border_alpha=round(ba, 3),
        highlight_alpha=hi_a,
        popup_alpha=round(pop, 3),
        chrome_alpha=round(chrome_a, 3),
        card_radius=cr,
        input_radius=ir,
        dropdown_radius=dr,
        button_radius=max(4, min(12, ir)),
        chip_radius=chip,
        text=c.get("text", "#e8f0fa"),
        muted=c.get("muted", "#8da2bc"),
        title=c.get("title", "#f2f7fe"),
        accent=c.get("accent", "#55a9ff"),
        accent_text=c.get("accent_text", "#8fcbff"),
        focus_ring=rgba(*accent_light, 0.88),
        hover_bg=rgba(*accent_rgb, 0.12),
        selected_bg=rgba(*accent_rgb, 0.24),
        selected_solid=_hex(_mix(table_rgb, accent_rgb, 0.24)),
        selected_border=rgba(*accent_light, 0.55),
        pressed_bg=rgba(*accent_rgb, 0.32),
        disabled_bg=rgba(*panel_rgb, 0.35),
        disabled_text=rgba(125, 143, 166, 0.72),
        input_hover_border=rgba(*accent_rgb, 0.36),
        selection_bg=rgba(*accent_rgb, 0.35),
        table_header_hover=rgba(*_mix(header_rgb, (255, 255, 255), 0.08), 0.82),
        menu_top_alpha=round(menu_top, 3),
        menu_bottom_alpha=round(menu_bottom, 3),
        check_off=images.get("check_off", ""),
        check_on=images.get("check_on", ""),
        check_partial=images.get("check_partial", ""),
        check_disabled=images.get("check_disabled", ""),
        radio_off=images.get("radio_off", ""),
        radio_on=images.get("radio_on", ""),
        radio_disabled=images.get("radio_disabled", ""),
        surface_hex=_hex(panel_rgb),
        table_surface=rgba(*table_rgb, table_alpha),
        table_alternate=rgba(*table_alt_rgb, table_alt_alpha),
        table_header=rgba(*header_rgb, header_alpha),
    )


def _glass_stylesheet(c: dict, opacity: int = 72, liquid: bool = True,
                      custom_bg: str | None = None,
                      custom_border: str | None = None,
                      card_opacity: int = 55,
                      edge_highlight: int = 60,
                      card_radius: int = 12,
                      input_radius: int = 8,
                      dropdown_radius: int = 10,
                      border_opacity: int = 55,
                      popup_opacity: int = 88,
                      chip_radius: int = 8, *, preview=False) -> str:
    """深空玻璃主题：半透明玻璃面板 + 边缘高光 + 蓝色环境光。

    liquid 对应“玻璃效果总开关”：关闭后仍保持同一套深蓝配色，
    只是不再绘制渐变、边缘高光与弹层玻璃反射，而不是切换成别的主题。
    控件样式统一由 ThemeTokens 适配层生成，原有参数全部继续生效。
    """
    t = build_tokens(c, opacity, liquid, custom_bg, custom_border, card_opacity,
                     edge_highlight, card_radius, input_radius, dropdown_radius,
                     border_opacity, popup_opacity, chip_radius)
    a = t.glass_alpha
    # 卡片 / 分组面板使用独立的不透明度：越低越通透，壁纸透出更多
    ca = max(0.08, min(1.0, int(card_opacity) / 100.0))
    # 新增设计令牌：边缘高光、圆角、边框透明度
    eh = max(0.0, min(1.0, int(edge_highlight) / 100.0))
    ba = max(0.0, min(1.0, int(border_opacity) / 100.0))
    cr = max(0, min(24, int(card_radius)))
    ir = max(0, min(20, int(input_radius)))
    dr = max(0, min(20, int(dropdown_radius)))
    global CURRENT_CARD_RADIUS, CURRENT_DROPDOWN_RADIUS
    if not preview:
        CURRENT_CARD_RADIUS = cr
        CURRENT_DROPDOWN_RADIUS = dr
    hi_a = round(0.88 * eh, 3) if liquid else 0.0

    def rgba(r: int, g: int, b: int, value: float) -> str:
        return f"rgba({r},{g},{b},{max(0.0, min(0.97, value)):.3f})"

    def rgba_rgb(rgb: tuple[int, int, int], value: float) -> str:
        return rgba(rgb[0], rgb[1], rgb[2], value)

    # 自定义底色：自动压暗，保证深色主题下的文字可读性
    bg_rgb = _hex_to_rgb(custom_bg) if custom_bg else None
    if bg_rgb:
        bg_rgb = background_color(custom_bg).getRgb()[:3]
        side_rgb = _mix(bg_rgb, (255, 255, 255), 0.06)
        panel_rgb = _mix(bg_rgb, (255, 255, 255), 0.11)
        bar_rgb = _mix(bg_rgb, (255, 255, 255), 0.08)
        input_rgb = _mix(bg_rgb, (0, 0, 0), 0.18)
        table_rgb = _mix(bg_rgb, (0, 0, 0), 0.12)
        table_alt_rgb = _mix(bg_rgb, (0, 0, 0), 0.06)
        header_rgb = _mix(bg_rgb, (255, 255, 255), 0.14)
    else:
        bg_rgb = (13, 20, 34)
        side_rgb = (21, 31, 48)
        panel_rgb = (35, 52, 75)
        bar_rgb = (25, 38, 56)
        input_rgb = (12, 21, 35)
        table_rgb = (17, 28, 44)
        table_alt_rgb = (21, 34, 54)
        header_rgb = (26, 41, 64)
    bg_hex = _hex(bg_rgb)
    table_hex = _hex(table_rgb)
    table_alt_hex = _hex(table_alt_rgb)
    header_hex = _hex(header_rgb)
    table_alpha = max(0.12, min(0.58, ca * 0.62))
    table_alt_alpha = max(0.10, min(0.48, ca * 0.52))
    header_alpha = max(0.22, min(0.72, ca * 0.78))
    table_surface = rgba_rgb(table_rgb, table_alpha)
    table_alternate = rgba_rgb(table_alt_rgb, table_alt_alpha)
    table_header = rgba_rgb(header_rgb, header_alpha)

    side_light = _mix(side_rgb, (150, 195, 245), 0.30)
    panel_light = _mix(panel_rgb, (150, 195, 245), 0.26)
    bar_light = _mix(bar_rgb, (150, 195, 245), 0.26)
    side_dark = _mix(side_rgb, (5, 10, 20), 0.55)
    bar_dark = _mix(bar_rgb, (5, 10, 20), 0.55)
    panel_dark = _mix(panel_rgb, (5, 10, 20), 0.55)

    # 自定义边框色 + 边框透明度：统一作用于面板、卡片、输入框、表格与弹层
    border_rgb = _hex_to_rgb(custom_border) if custom_border else None
    if border_rgb:
        border_solid = rgba_rgb(border_rgb, 0.55 + 0.40 * ba)
        border_soft = rgba_rgb(border_rgb, 0.25 + 0.45 * ba)
        border_faint = rgba_rgb(border_rgb, 0.10 + 0.30 * ba)
    else:
        border_solid = f"rgba(255,255,255,{round(0.08 + 0.18 * ba, 3)})"
        border_soft = f"rgba(255,255,255,{round(0.05 + 0.14 * ba, 3)})"
        border_faint = f"rgba(255,255,255,{round(0.03 + 0.08 * ba, 3)})"
    # Qt 在滚动视口首行重复绘制半透明网格，叠色后会显示为固定亮线。
    # 先按主题合成不透明颜色，使同一位置反复绘制也保持一致。
    grid_tint = border_rgb or (255, 255, 255)
    grid_alpha = (0.10 + 0.30 * ba) if border_rgb else (0.055 + 0.08 * ba)
    grid_color = _hex(_mix(table_rgb, grid_tint, grid_alpha))
    # 边缘高光：顶部 / 左侧一条更亮的描边，模拟玻璃切面
    border_high = rgba_rgb(_mix(border_rgb or (200,232,255), (255,255,255), 0.1), hi_a) if liquid and eh else border_soft

    # 外壳（标题栏 / 侧边栏 / 顶栏 / 状态栏）使用独立且更低的不透明度：
    # 内容卡片跟随“玻璃不透明度”设置，外壳保持通透，壁纸 / 桌面画面能透出来。
    chrome_a = max(0.12, min(0.42, 0.10 + 0.30 * a))
    side_base = rgba_rgb(side_rgb, chrome_a)
    panel_base = rgba_rgb(panel_rgb, ca)
    bar_base = rgba_rgb(bar_rgb, chrome_a)
    input_base = rgba_rgb(input_rgb, max(0.22, a * 0.55))
    chevron = _chevron_path()
    spin_up = _spin_arrow_path(True)
    spin_down = _spin_arrow_path(False)

    if liquid:
        side_bg = ("qlineargradient(x1:0, y1:0, x2:0.55, y2:1, "
                   f"stop:0 {rgba_rgb(side_light, chrome_a + 0.10)}, "
                   f"stop:0.16 {rgba_rgb(side_rgb, chrome_a)}, "
                   f"stop:0.86 {rgba_rgb(side_dark, chrome_a)}, "
                   f"stop:1 {rgba_rgb(side_dark, chrome_a + 0.06)})")
        bar_bg = ("qlineargradient(x1:0, y1:0, x2:0, y2:1, "
                  f"stop:0 {rgba_rgb(bar_light, chrome_a + 0.10)}, "
                  f"stop:0.55 {rgba_rgb(bar_rgb, chrome_a)}, "
                  f"stop:1 {rgba_rgb(bar_dark, chrome_a)})")
        card_bg = ("qlineargradient(x1:0, y1:0, x2:0.7, y2:1, "
                   f"stop:0 {rgba_rgb(panel_light, ca + 0.10)}, "
                   f"stop:0.28 {panel_base}, "
                   f"stop:1 {rgba_rgb(panel_dark, ca)})")
        input_bg = ("qlineargradient(x1:0, y1:0, x2:0, y2:1, "
                    f"stop:0 {rgba_rgb(_mix(input_rgb, (120, 170, 230), 0.25), a * 0.55 + 0.10)}, "
                    f"stop:0.30 {input_base}, "
                    f"stop:1 {rgba_rgb(_mix(input_rgb, (0, 0, 0), 0.30), a * 0.55)})")
        tab_bg = ("qlineargradient(x1:0, y1:0, x2:0, y2:1, "
                  f"stop:0 {rgba_rgb(bar_light, ca * 0.8 + 0.08)}, stop:1 {panel_base})")
        edge = (f"border:1px solid {border_soft};"
                f"border-top:1px solid {border_high};"
                f"border-left:1px solid {border_high};")
        edge_soft = (f"border:1px solid {border_soft};"
                     f"border-top:1px solid {border_high};")
        panel_bar = rgba_rgb(panel_rgb, max(0.08, ca * 0.9))
        nav_selected_bg = ("qlineargradient(x1:0, y1:0, x2:0, y2:1, "
                           "stop:0 rgba(130,196,255,0.32), stop:1 rgba(85,169,255,0.16))")
        nav_selected_border = "border:1px solid rgba(150,210,255,0.35);"
        btn_bg = ("qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #6ab6f7, "
                  "stop:0.45 #3c8bda, stop:1 #2a6dbb)")
        btn_hover = ("qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #83c8ff, "
                     "stop:0.45 #4c9be8, stop:1 #3579c8)")
        btn_border = ("border:1px solid rgba(160,215,255,0.55);"
                      "border-top:1px solid rgba(232,247,255,0.85);")
        btn_pressed = ("background:#2a6dbb; padding-top:8px; padding-bottom:6px;")
        ghost_bg = "rgba(255,255,255,0.05)"
        ghost_border = ("border:1px solid rgba(255,255,255,0.18);"
                        "border-top:1px solid rgba(255,255,255,0.32);")
        # 弹出层（下拉列表 / 菜单 / 提示）保持较高不透明度：
        # 既能透出一点背景玻璃感，又不会因为太透明导致文字发虚或出现“先黑后透明”。
        popup_top = _mix(panel_rgb, (125, 165, 215), 0.18)
        popup_bottom = _mix(panel_rgb, (0, 0, 0), 0.24)
        menu_bg = ("qlineargradient(x1:0, y1:0, x2:0, y2:1, "
                   f"stop:0 {rgba_rgb(popup_top, t.menu_top_alpha)}, "
                   f"stop:1 {rgba_rgb(popup_bottom, t.menu_bottom_alpha)})")
        letter_bg = "rgba(255,255,255,0.05)"
    else:
        side_bg = side_base
        bar_bg = bar_base
        card_bg = panel_base
        input_bg = input_base
        tab_bg = bar_base
        edge = f"border:1px solid {border_soft};"
        edge_soft = edge
        panel_bar = rgba_rgb(panel_rgb, max(0.08, ca * 0.9))
        nav_selected_bg = "rgba(85,169,255,0.20)"
        nav_selected_border = "border:1px solid transparent;"
        btn_bg = "qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #3c8bda, stop:1 #2a6dbb)"
        btn_hover = "qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #4c9be8, stop:1 #3579c8)"
        btn_border = "border:1px solid rgba(140,200,255,0.45);"
        btn_pressed = "background:#2a6dbb;"
        ghost_bg = "rgba(255,255,255,0.04)"
        ghost_border = "border:1px solid rgba(255,255,255,0.16);"
        # 关闭玻璃特效后仍保持深蓝面板，只是不再叠加渐变与高光
        menu_bg = rgba_rgb(_mix(panel_rgb, (0, 0, 0), 0.10),
                           max(0.70, t.menu_top_alpha))
        letter_bg = "transparent"

    if preview:
        # 设置页使用全局样式的渐变、透明度与描边，预览时不更新全局圆角。
        return f"""
        #pvCanvas, #cardPreview {{ background:transparent; {edge} border-radius:{cr}px; }}
        #pvSide {{ background:{side_bg}; border:0; border-right:1px solid {border_soft};
            border-top-left-radius:{max(0, cr-1)}px; border-bottom-left-radius:{max(0, cr-1)}px; }}
        #cpCard {{ background:{card_bg}; {edge} border-radius:{cr}px; }}
        #pvInput, #pvCombo {{ background:{input_bg}; {edge_soft} border-radius:{ir}px; }}
        #pvTable {{ background:{table_surface}; border:1px solid {border_faint}; border-radius:{cr}px; }}
        #pvRow {{ background:transparent; border-bottom:1px solid {grid_color}; }}
        #pvRowHover {{ background:{t.selected_solid}; }}
        #pvPrimary {{ background:{btn_bg}; {btn_border} border-radius:{t.button_radius}px; color:#f4faff; }}
        #pvGhost {{ background:{ghost_bg}; {ghost_border} border-radius:{t.button_radius}px; }}
        #pvPrimary, #pvGhost {{ padding:4px 10px; font-size:8.5pt; }}
        QLabel {{ background:transparent; color:{c["text"]}; }}
        #pvMuted, #cpTitle, #cpDetail {{ color:{c["muted"]}; font-size:8.5pt; }}
        #cpHead {{ color:{c["title"]}; font-size:9pt; font-weight:600; }}
        #cpValue {{ color:{c["accent"]}; font-size:15pt; font-weight:700; }}
        #pvLogo {{ color:{c["accent"]}; font-size:10pt; font-weight:700; }}
        #pvNav, #pvNavSel {{ color:#b9c9dc; font-size:8.5pt; padding:4px 8px; border-radius:7px; }}
        #pvNavSel {{ color:{c["accent_text"]}; font-weight:600; background:{nav_selected_bg}; }}
        """

    return f"""
    QWidget {{ background:transparent; color:{c['text']}; font-family:'Microsoft YaHei UI'; font-size:10pt; }}
    QMainWindow, QDialog {{ background:{bg_hex}; }}
    QDialog#themedDialog {{ background:{bg_hex}; }}
    QDialog#themedDialog #dialogTitlebar {{ background:{bar_bg}; border:1px solid {border_soft}; border-radius:{min(cr, 12)}px; }}
    QDialog#themedDialog #muted {{ color:#adc0d7; }}
    QDialog#themedDialog #dialogTitle {{ color:{c['title']}; font-weight:600; background:transparent; }}
    QDialog#themedDialog #dialogClose {{ background:transparent; border:0; color:{c['text']}; font-size:15pt; padding:0; }}
    QDialog#themedDialog #dialogClose:hover {{ background:rgba(255,90,100,0.75); }}
    QDialog#themedDialog #snapshotTable {{ border:1px solid {border_soft}; }}

    QMessageBox {{ background:{card_bg}; }}
    QMessageBox QLabel {{ background:transparent; color:{c['text']}; }}
    QMessageBox QPushButton {{ min-width:76px; }}
    #backdrop {{ background:transparent; }}
    #titlebar {{ background:{side_bg}; border-bottom:1px solid {border_soft}; }}
    #titlebarLogo {{ color:{c['accent']}; font-size:13pt; background:transparent; }}
    #windowTitle {{ color:{c['title']}; font-size:9.5pt; font-weight:600; background:transparent; }}
    #windowVersion {{ color:{c['muted']}; font-size:8.5pt; background:transparent; }}
    QPushButton#winBtn {{
        background:transparent; border:0; border-radius:6px;
        color:#c2d3e6; font-size:11pt; padding:0;
    }}
    QPushButton#winBtn:hover {{ background:rgba(255,255,255,0.10); color:#eaf4ff; }}
    QPushButton#winClose {{
        background:transparent; border:0; border-radius:6px;
        color:#c2d3e6; font-size:10pt; padding:0;
    }}
    QPushButton#winClose:hover {{ background:#c94a4a; color:#ffffff; }}
    #sidebar {{
        background:{side_bg};
        {edge}
        border-radius:{cr}px;
    }}
    #topbar {{
        background:{bar_bg};
        {edge}
        border-radius:{cr}px;
    }}
    #logo {{ font-size:17pt; font-weight:700; color:#7bc0ff; background:transparent; }}
    #muted {{ color:{c['muted']}; font-size:9pt; background:transparent; }}
    #pageTitle {{ font-size:19pt; font-weight:700; color:{c['title']}; }}
    #section {{ font-size:15pt; font-weight:650; color:{c['title']}; }}
    #nav {{ border:0; background:transparent; outline:0; }}
    #nav::item {{ padding:13px 12px; border-radius:9px; margin:3px 2px; color:#b9c9dc; border:1px solid transparent; }}
    #nav::item:selected {{
        background:{nav_selected_bg}; color:#9dd2ff; font-weight:600;
        {nav_selected_border}
    }}
    #nav::item:hover {{ background:rgba(85,169,255,0.10); }}
    #card {{
        background:{card_bg};
        {edge}
        border-radius:{cr}px;
    }}
    #metric {{ font-size:25pt; font-weight:700; color:#77c4ff; background:transparent; }}
    #cardTitle {{ color:{c['muted']}; font-size:9pt; background:transparent; }}
    #cardDetail {{ color:{c['muted']}; font-size:8.5pt; background:transparent; }}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        background:{input_bg}; {edge_soft} border-radius:{ir}px;
        padding:7px 9px; color:{c['text']}; selection-background-color:rgba(85,169,255,0.35);
    }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border:1px solid rgba(110,190,255,0.85);
        border-top:1px solid rgba(190,230,255,0.95);
    }}
    QSpinBox::up-button, QDoubleSpinBox::up-button {{
        subcontrol-origin:border; subcontrol-position:top right; width:16px;
        background:rgba(255,255,255,0.06); border:0;
        border-top-right-radius:{ir}px; margin:2px 2px 0 0;
    }}
    QSpinBox::down-button, QDoubleSpinBox::down-button {{
        subcontrol-origin:border; subcontrol-position:bottom right; width:16px;
        background:rgba(255,255,255,0.06); border:0;
        border-bottom-right-radius:{ir}px; margin:0 2px 2px 0;
    }}
    QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
    QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
        background:rgba(85,169,255,0.28);
    }}
    QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
        image:url("{spin_up}"); width:9px; height:6px;
    }}
    QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
        image:url("{spin_down}"); width:9px; height:6px;
    }}
    QFrame#comboPopup {{ background:transparent; border:0; }}
    /* 下拉弹出层：与主界面一致的玻璃面板，但不做过度透明，保证列表可读。
       #comboPopupView 为 widgets.QComboBox 的专属 objectName，优先级高于通用规则。 */
    QComboBox QAbstractItemView {{
        background:{menu_bg}; color:{c['text']};
        border:1px solid {border_soft}; border-top:1px solid {border_high};
        border-radius:{dr}px; selection-background-color:rgba(85,169,255,0.26);
        selection-color:{c['text']}; outline:0; padding:4px;
    }}
    QListView#comboPopupView {{
        background:{menu_bg}; color:{c['text']};
        border:1px solid {border_soft}; border-top:1px solid {border_high};
        border-radius:{dr}px;
        selection-background-color:rgba(85,169,255,0.26); selection-color:{c['text']};
        outline:0; padding:4px;
    }}
    QListView#comboPopupView::viewport {{ border:0; }}
    QComboBox QAbstractItemView::item {{
        padding:6px 10px; border-radius:{max(2, dr - 4)}px; min-height:22px;
    }}
    QComboBox QAbstractItemView::item:hover {{ background:rgba(85,169,255,0.14); }}
    QComboBox QAbstractItemView::item:selected {{ background:rgba(85,169,255,0.26); color:{c['text']}; }}
    QComboBox {{ padding-right:26px; }}
    QComboBox::drop-down {{
        subcontrol-origin:padding; subcontrol-position:center right;
        width:24px; border:0; background:transparent;
    }}
    QComboBox::down-arrow {{ image:url("{chevron}"); width:14px; height:14px; }}
    QPushButton {{
        background:{btn_bg};
        {btn_border} border-radius:8px;
        padding:7px 14px; color:#f4faff;
    }}
    QPushButton:hover {{
        background:{btn_hover};
        border:1px solid rgba(170,220,255,0.78);
        border-top:1px solid rgba(240,250,255,0.95);
    }}
    QPushButton:pressed {{ {btn_pressed} }}
    QPushButton:disabled {{
        background:rgba(35,52,75,0.45); color:#7d8fa6; border-color:rgba(255,255,255,0.08);
    }}
    QPushButton#ghost {{
        background:{ghost_bg};
        {ghost_border} color:#d7e5f5;
    }}
    QPushButton#ghost:hover {{
        background:rgba(85,169,255,0.16); border:1px solid rgba(85,169,255,0.55);
        border-top:1px solid rgba(170,220,255,0.75);
    }}
    QPushButton#danger {{
        background:rgba(180,70,70,0.28); border:1px solid rgba(235,120,120,0.55);
        border-top:1px solid rgba(255,180,180,0.65); color:#ffd9d9;
    }}
    QPushButton#danger:hover {{ background:rgba(205,85,85,0.42); }}
    QPushButton#letter, QPushButton#letterAll {{
        background:{letter_bg}; border:1px solid rgba(255,255,255,0.14);
        border-radius:6px; color:{c['muted']}; font-size:8pt; padding:1px 4px;
    }}
    QPushButton#letter:hover, QPushButton#letterAll:hover {{
        background:rgba(85,169,255,0.18); color:#dcecff;
        border-color:rgba(160,215,255,0.55);
    }}
    QPushButton#letter:checked, QPushButton#letterAll:checked {{
        background:qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(140,205,255,0.38), stop:1 rgba(85,169,255,0.22));
        border-color:rgba(170,225,255,0.80); color:#f4faff; font-weight:600;
    }}
    QPushButton#letter:disabled {{
        background:transparent; border-color:rgba(255,255,255,0.06);
        color:rgba(140,160,184,0.40);
    }}
    QTreeWidget, QListWidget {{
        background:{table_surface}; alternate-background-color:{table_alternate};
        gridline-color:{border_faint}; border:1px solid {border_soft};
        border-radius:{cr}px; selection-background-color:{t.selected_solid};
        selection-color:{c['text']}; outline:0;
    }}
    QTableWidget {{
        background:{table_surface}; alternate-background-color:{table_alternate};
        gridline-color:{grid_color}; border:1px solid {border_faint};
        border-radius:{cr}px; selection-background-color:{t.selected_solid};
        selection-color:{c['text']}; outline:0;
    }}
    QTableWidget::item {{ padding:5px; border:0; background:transparent; }}
    QTableWidget::item:hover, QListWidget::item:hover {{ background:rgba(85,169,255,0.10); }}
    QTableWidget::item:selected, QListWidget::item:selected {{ background:{t.selected_solid}; }}
    QTableWidget QHeaderView:horizontal {{
        background:{table_header}; border:0;
        border-top-left-radius:{max(0,cr-1)}px; border-top-right-radius:{max(0,cr-1)}px;
    }}
    QTableWidget QHeaderView::section {{
        background:transparent; color:#a9c2dc; padding:8px; border:0;
        border-right:1px solid {border_faint};
        border-bottom:1px solid {border_faint};
    }}
    QTabWidget::pane {{
        border:1px solid {border_soft}; border-top:1px solid {border_high};
        border-radius:{cr}px; background:{panel_base}; top:0px;
    }}
    QTabBar::tab {{
        background:{tab_bg};
        border:1px solid {border_soft}; border-top:1px solid {border_high};
        padding:9px 18px; margin-right:6px; margin-bottom:10px;
        border-radius:{ir}px; color:{c['muted']};
    }}
    QTabBar::tab:hover {{
        border:1px solid rgba(120,180,240,0.42);
        border-top:1px solid {border_high};
    }}
    QTabBar::tab:selected {{
        background:rgba(85,169,255,0.20); color:{c['accent_text']};
        border:1px solid rgba(130,195,255,0.55);
        border-top:1px solid rgba(200,235,255,0.80);
    }}
    QPlainTextEdit, QTextEdit {{
        background:{table_surface}; border:1px solid {border_soft};
        border-radius:{ir}px; padding:6px;
    }}
    QCheckBox, QRadioButton {{ background:transparent; spacing:8px; }}
    QCheckBox::indicator, QRadioButton::indicator {{ width:15px; height:15px; }}
    QSlider {{
        background:transparent; border:0;
    }}
    QSlider::groove:horizontal {{
        height:6px; background:rgba(35,52,75,0.92);
        border:1px solid rgba(255,255,255,0.16); border-radius:3px;
    }}
    QSlider::add-page:horizontal {{
        background:rgba(35,52,75,0.92); border-radius:3px;
    }}
    QSlider::sub-page:horizontal {{
        background:qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #42d6cf, stop:1 #55a9ff);
        border-radius:3px;
    }}
    QSlider::handle:horizontal {{
        width:14px; height:14px; margin:-5px 0; border-radius:7px;
        background:#eaf4ff; border:1px solid #55a9ff;
    }}
    QGroupBox {{
        border:1px solid {border_faint}; border-top:1px solid {border_soft};
        border-radius:{cr}px;
        margin-top:32px; padding-top:14px; background:{panel_bar};
    }}
    QGroupBox::title {{
        subcontrol-origin:margin; left:12px; padding:0 6px; color:{c['accent_text']};
    }}
    QScrollArea {{ border:0; background:transparent; }}
    QScrollArea > QWidget > QWidget {{ background:transparent; }}
    QScrollBar:vertical {{ background:transparent; width:10px; margin:0; }}
    QScrollBar::handle:vertical {{
        background:rgba(255,255,255,0.18); border-radius:4px; min-height:30px;
    }}
    QScrollBar::handle:vertical:hover {{ background:rgba(85,169,255,0.55); }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background:transparent; }}
    QScrollBar:horizontal {{ background:transparent; height:10px; margin:0; }}
    QScrollBar::handle:horizontal {{
        background:rgba(255,255,255,0.18); border-radius:4px; min-width:30px;
    }}
    QScrollBar::handle:horizontal:hover {{ background:rgba(85,169,255,0.55); }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width:0; }}
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background:transparent; }}
    QStatusBar {{
        background:{bar_base}; color:#9db4cc;
        border-top:1px solid rgba(255,255,255,0.10);
    }}
    QToolTip {{
        background:{menu_bg}; color:{c['text']};
        border:1px solid {border_soft}; border-top:1px solid {border_high};
        border-radius:{ir}px; padding:6px 9px;
    }}
    QProgressBar {{
        background:{table_hex}; border:1px solid {border_soft};
        border-radius:7px; text-align:center; height:16px;
    }}
    QProgressBar::chunk {{
        background:qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #42d6cf, stop:1 #55a9ff);
        border-radius:6px;
    }}
    QMenu {{
        background:{menu_bg}; {edge}
        border-radius:{dr}px; padding:5px;
    }}
    QMenu::item {{
        padding:6px 18px; border-radius:{max(2, dr - 4)}px; color:{c['text']};
    }}
    QMenu::item:selected {{ background:rgba(85,169,255,0.24); color:{c['title']}; }}
    QMenu::item:disabled {{ color:{c['muted']}; }}
    QMenu::separator {{ height:1px; background:{border_faint}; margin:5px 10px; }}
    QMessageBox, QInputDialog, QFileDialog {{
        background:{bg_hex};
    }}
    QMessageBox QLabel, QInputDialog QLabel, QFileDialog QLabel {{
        background:transparent; color:{c['text']};
    }}
    QFileDialog QListView, QFileDialog QTreeView, QFileDialog QTableView {{
        background:{table_surface}; alternate-background-color:{table_alternate};
        border:1px solid {border_soft}; border-radius:{cr}px; outline:0;
    }}

    /* ---------- 2.0 令牌化控件：按钮 / 输入 / 下拉 / 表格 / 标签页 / 复选 / 弹窗 ---------- */
    QPushButton:focus {{ border:1px solid {t.focus_ring}; }}
    QPushButton:default {{ border:1px solid {t.focus_ring}; }}
    QPushButton#ghost:pressed {{ background:{t.pressed_bg}; }}
    QPushButton#danger:pressed {{ background:rgba(220,100,100,0.52); }}
    QPushButton#letter:pressed {{ background:{t.pressed_bg}; }}

    QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
        border:1px solid {t.input_hover_border};
    }}
    QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled,
    QPlainTextEdit:disabled, QTextEdit:disabled {{
        background:{t.disabled_bg}; color:{t.disabled_text};
        border:1px solid rgba(255,255,255,0.08);
    }}
    QLineEdit[readOnly="true"] {{ color:{c['muted']}; }}
    QComboBox QLineEdit {{ background:transparent; border:0; padding:0; }}
    QComboBox::drop-down:hover {{
        background:{t.hover_bg};
        border-top-right-radius:{t.input_radius}px;
        border-bottom-right-radius:{t.input_radius}px;
    }}
    QComboBox QAbstractItemView::item {{ min-height:26px; padding:6px 10px; }}

    QCheckBox::indicator, QRadioButton::indicator {{ width:16px; height:16px; }}
    QTableWidget#pluginTable::indicator {{
        width:16px; height:16px; border:1px solid #688bb0; border-radius:4px; background:#142235;
    }}
    QTableWidget#pluginTable::indicator:checked {{
        background:#2878c2; border-color:#8fd0ff; image:url("{t.check_on}");
    }}
    QCheckBox::indicator {{ image:url("{t.check_off}"); }}
    QCheckBox::indicator:checked {{ image:url("{t.check_on}"); }}
    QCheckBox::indicator:indeterminate {{ image:url("{t.check_partial}"); }}
    QCheckBox::indicator:disabled {{ image:url("{t.check_disabled}"); }}
    QRadioButton::indicator {{ image:url("{t.radio_off}"); }}
    QRadioButton::indicator:checked {{ image:url("{t.radio_on}"); }}
    QRadioButton::indicator:disabled {{ image:url("{t.radio_disabled}"); }}
    QCheckBox:disabled, QRadioButton:disabled {{ color:{t.disabled_text}; }}

    QTableView {{
        background:{table_surface}; alternate-background-color:{table_alternate};
        gridline-color:{grid_color}; border:1px solid {border_faint};
        border-radius:{cr}px; selection-background-color:{t.selected_solid};
        selection-color:{c['text']}; outline:0;
    }}
    QTableView::item {{ padding:5px; border:0; background:transparent; }}
    QTableView::item:hover {{ background:{t.hover_bg}; }}
    QTableWidget::item:selected, QListWidget::item:selected,
    QTreeWidget::item:selected, QTableView::item:selected {{
        background:{t.selected_solid}; color:{c['title']};
    }}
    QTableWidget::item:focus, QListWidget::item:focus,
    QTreeWidget::item:focus, QTableView::item:focus {{
        border:0;
    }}
    QTableWidget QHeaderView::section:hover {{ color:{c["title"]}; }}
    QTableCornerButton::section {{
        background:{t.table_header}; border:0;
        border-top:1px solid {border_solid};
        border-right:1px solid {border_faint};
    }}
    QAbstractScrollArea::corner {{ background:transparent; border:0; }}

    QTabBar::tab:disabled {{ color:{t.disabled_text}; border-color:rgba(255,255,255,0.06); }}
    QTabBar QToolButton {{
        background:{t.hover_bg}; border:1px solid {border_soft};
        border-radius:{max(4, t.button_radius - 2)}px; color:{c['text']};
    }}
    QTabBar QToolButton:hover {{ background:{t.selected_bg}; }}

    QScrollBar::handle:vertical:pressed, QScrollBar::handle:horizontal:pressed {{
        background:rgba(130,198,255,0.78);
    }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background:transparent; }}

    QDialogButtonBox QPushButton {{ min-width:82px; }}
    QSplitter::handle {{ background:transparent; }}
    QSplitter::handle:hover {{ background:{t.hover_bg}; }}
    QToolBar {{ background:transparent; border:0; spacing:6px; }}
    QToolBar QToolButton {{
        background:transparent; border:1px solid transparent;
        border-radius:{t.button_radius}px; padding:4px 8px; color:{c['text']};
    }}
    QToolBar QToolButton:hover {{
        background:{t.hover_bg}; border-color:{t.selected_border};
    }}

    QMenu::item:selected {{ background:{t.selected_bg}; color:{c['title']}; }}
    QMenu::item:pressed {{ background:{t.pressed_bg}; }}
    QMenu::indicator {{ width:14px; height:14px; }}
    QMenu::icon {{ margin-left:6px; }}
    QToolTip {{ color:{c['text']}; }}

    QDialog#themedDialog QLineEdit, QDialog#themedDialog QComboBox,
    QDialog#themedDialog QSpinBox, QDialog#themedDialog QDoubleSpinBox {{
        background:{input_bg}; border-radius:{ir}px;
    }}

    QMessageBox QPushButton, QInputDialog QPushButton, QFileDialog QPushButton {{
        min-width:80px; border-radius:{t.button_radius}px;
    }}
    """


def preview_stylesheet(**values) -> str:
    return _glass_stylesheet(BASE["glass"], preview=True, **values)


def stylesheet(theme: str = DEFAULT_THEME, glass_opacity: int = 72,
               liquid: bool = True, custom_bg: str | None = None,
               custom_border: str | None = None, card_opacity: int = 55,
               edge_highlight: int = 60, card_radius: int = 12,
               input_radius: int = 8, dropdown_radius: int = 10,
               border_opacity: int = 55, popup_opacity: int = 88,
               chip_radius: int = 8) -> str:
    """生成全局样式。

    软件只保留深空玻璃一个主题，theme 参数仅为兼容旧调用方保留：
    传入任何其它主题名都会被当作深空玻璃处理，不再存在多主题分支。
    所有参数来自原有 manager.json，新增参数均有默认值，旧配置可直接读取。
    """
    return _glass_stylesheet(BASE["glass"], glass_opacity, liquid,
                             custom_bg, custom_border, card_opacity,
                             edge_highlight, card_radius, input_radius,
                             dropdown_radius, border_opacity, popup_opacity,
                             chip_radius)
