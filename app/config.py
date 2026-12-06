"""全局常量与默认设置。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "Blender 管家"
APP_VERSION = "1.0"
APP_VERSION_TAG = "V1"
SCHEMA_VERSION = 2

GITHUB_OWNER = "XuanSi666"
GITHUB_REPO = "Blender-Manager-CN"
GITHUB_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}"
GITHUB_RELEASES_URL = f"{GITHUB_URL}/releases"

GITHUB_HINT = "纯本地运行，不上传任何插件或路径信息"


def app_base_dir() -> Path:
    """程序所在目录：打包后是 exe 所在目录，源码运行则是项目根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def is_portable() -> bool:
    """便携模式：exe 同级存在 portable.flag 或 data 目录时，数据写在程序目录内。"""
    base = app_base_dir()
    if (base / "portable.flag").is_file():
        return True
    return bool(getattr(sys, "frozen", False)) and (base / "data").is_dir()


def bootstrap_dir() -> Path:
    """固定的引导数据目录，保存 manager.json（或数据目录指针）。

    便携版不再写入 %APPDATA%，所有数据都放在程序目录下的 data 文件夹，
    整个文件夹拷走即可继续使用。
    """
    if is_portable():
        path = app_base_dir() / "data"
    else:
        base = os.environ.get("APPDATA")
        root = Path(base) if base else Path.home() / ".config"
        path = root / "BlenderManagerCN"
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_backup_dir() -> Path:
    return bootstrap_dir() / "backups"


def default_log_dir() -> Path:
    return bootstrap_dir() / "logs"


DEFAULT_SETTINGS = {
    "scan_dirs": [],
    "extra_addon_dirs": [],
    "backup_dir": "",
    "log_dir": "",
    "test_timeout": 120,
    "test_concurrency": 2,
    "notify_on_test_finish": True,
    # 唯一主题：深空玻璃。theme 字段保留用于兼容旧配置，旧值会在启动时自动迁移。
    "theme": "glass",
    "liquid_glass": True,        # 玻璃效果总开关：只控制高光/渐变/反射，不切换主题
    "glass_opacity": 72,
    "card_opacity": 55,          # 0~100，全软件卡片 / 分组面板透明度（卡片列表透明度）
    "version_popup_opacity": 88,  # 弹层 / 版本卡片弹出列表整体透明度（兼容旧配置）
    "edge_highlight": 60,        # 0~100，玻璃边缘高光强度
    "card_radius": 12,           # 0~24，卡片 / 分组面板圆角
    "input_radius": 8,           # 0~20，输入框 / 文本框圆角
    "dropdown_radius": 10,       # 0~20，下拉列表 / 菜单圆角
    "border_opacity": 55,        # 0~100，边框透明度
    "custom_bg": "",
    "custom_border": "",
    "version_chip_radius": 8,
    # 任务栏式版本卡片栏：显示位置（top 上方 / right 右侧 / bottom 底部）
    "version_bar_position": "top",
    # 版本使用统计：{exe 小写: {"count": 启动次数, "last_used": 最近启动时间}}
    "version_usage": {},
    "confirm_before_test": True,
    "data_dir": "",
    "keep_test_logs": True,
    "default_install_mode": "auto",
    "auto_install_bridge": True,
    "prefs_autosave": True,
    "prefs_keep_count": 10,
    # 动态壁纸 / 背景：本地视频（.mp4/.webm/...）、动图 .gif 或静态图片
    "wallpaper_path": "",
    "wallpaper_darkness": 35,   # 0~100，盖在壁纸上的暗化蒙版，保证文字可读
    "wallpaper_blur": 0,        # 0~100，虚化强度（通过缩放实现，零 GPU 依赖）
    "wallpaper_pause_blender": True,
    "wallpaper_refresh_rate": 20,  # 壁纸画面更新上限，不改变视频解码帧率
    "wallpaper_muted": True,
    "wallpaper_volume": 30,
    "wallpaper_speed": 1.0,
    "wallpaper_pause_when_away": False,
    # 自定义软件图标（标题栏 + 任务栏 + 托盘），空则使用内置默认图标
    "app_icon_path": "",
}


def default_settings() -> dict:
    s = dict(DEFAULT_SETTINGS)
    s["backup_dir"] = str(default_backup_dir())
    s["log_dir"] = str(default_log_dir())
    s["data_dir"] = str(bootstrap_dir())
    return s


def common_scan_dirs() -> list[str]:
    """Blender 常见安装位置，仅作为自动扫描候选，不会写进用户数据。"""
    roots: list[str] = []
    env = os.environ
    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        value = env.get(key)
        if value:
            roots.append(str(Path(value) / "Blender Foundation"))
    roots.append(r"C:\Program Files\Blender Foundation")
    roots.append(str(Path.home() / "blender"))
    roots.append(r"D:\Blender")
    roots.append(r"B:\blender")
    return [p for p in roots if Path(p).exists()]


def common_shared_addon_dirs() -> list[str]:
    """常见的多版本共享插件目录。

    B:\\blender\\plugin\\addons 这类目录不属于任何单个 Blender 版本，
    但登记过的版本都可以加载它；B:\\blender\\blender5plugin\\addons 等同理。
    除固定候选外，还自动识别 B:\\blender 下所有形如 xxx\\addons 的自定义目录，
    这样新增自定义插件目录后无需再手动登记。
    """
    candidates = [os.environ.get("BLENDER_SHARED_ADDONS", ""),
                  r"B:\blender\plugin\addons",
                  r"B:\blender\blender5plugin\addons"]
    base = Path(r"B:\blender")
    try:
        if base.is_dir():
            for child in base.iterdir():
                addons = child / "addons"
                if child.is_dir() and addons.is_dir():
                    candidates.append(str(addons))
    except OSError:
        pass
    result: list[str] = []
    for raw in candidates:
        if not raw:
            continue
        path = Path(raw)
        if path.is_dir() and str(path) not in result:
            result.append(str(path))
    return result


def is_windows() -> bool:
    return sys.platform.startswith("win")
