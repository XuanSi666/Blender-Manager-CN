"""Windows 10 / 11 原生窗口适配：深色标题栏、圆角、Mica 背衬（可选）。

说明：
- QSS 的半透明只是“控件内半透明”，并不等于系统级背景模糊；
- Windows 11 22H2+ 可通过 DWM 的 DWMWA_SYSTEMBACKDROP_TYPE 使用 Mica；
- Windows 10 没有该接口，全部调用都会失败并静默跳过，界面回退到
  程序内绘制的蓝色环境光 + 半透明面板，不会出现黑屏或透明异常。
"""
from __future__ import annotations

import ctypes
import sys

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_CAPTION_COLOR = 35
DWMWA_BORDER_COLOR = 34
DWMWA_SYSTEMBACKDROP_TYPE = 38

DWMWCP_ROUND = 2
DWMSBT_NONE = 1
DWMSBT_MAINWINDOW = 2  # Mica

# DWM 颜色是 0x00BBGGRR，而不是常见的 RGB 顺序
_CAPTION = 0x0022140D   # #0D1422
_BORDER = 0x004C3626    # #26364C


def _set_int(dwm, hwnd: int, attribute: int, value: int) -> bool:
    data = ctypes.c_int(value)
    try:
        return dwm.DwmSetWindowAttribute(
            hwnd, attribute, ctypes.byref(data), ctypes.sizeof(data)) == 0
    except Exception:
        return False


def apply_window_effects(window, glass: bool = True) -> None:
    """给顶层窗口加原生深色标题栏 / 圆角；glass 时尝试 Win11 Mica。"""
    if not sys.platform.startswith("win"):
        return
    try:
        hwnd = int(window.winId())
    except Exception:
        return
    try:
        dwm = ctypes.windll.dwmapi
    except Exception:
        return

    # 深色标题栏：Win11 用 20，旧版 Win10 用 19，失败就保持系统默认
    if not _set_int(dwm, hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 1):
        _set_int(dwm, hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE_OLD, 1)

    # Win11 圆角窗口，Win10 调用无效但不影响运行
    _set_int(dwm, hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND)
    _set_int(dwm, hwnd, DWMWA_CAPTION_COLOR, _CAPTION)
    _set_int(dwm, hwnd, DWMWA_BORDER_COLOR, _BORDER)

    # Mica 仅 Windows 11 22H2（build 22621）以上支持，失败自动回退
    try:
        build = sys.getwindowsversion().build
    except Exception:
        build = 0
    if build >= 22621:
        _set_int(dwm, hwnd, DWMWA_SYSTEMBACKDROP_TYPE,
                 DWMSBT_MAINWINDOW if glass else DWMSBT_NONE)
