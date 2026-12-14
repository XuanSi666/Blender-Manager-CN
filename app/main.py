"""Blender 管家 入口。"""
from __future__ import annotations

import sys
import traceback
from pathlib import Path

if not getattr(sys, "frozen", False):
    ROOT = Path(__file__).resolve().parent.parent
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QLibraryInfo, QTranslator
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from app.config import APP_NAME, app_base_dir
from app.ui.message_box import QMessageBox

# 源码运行是项目根目录，打包后是 exe 所在目录，crash.log 始终写在程序旁边
ROOT = app_base_dir()


def _set_app_user_model_id() -> None:
    """设置 Windows 任务栏分组 ID，让自定义窗口图标能在任务栏上生效。

    仅设置窗口图标时，通过 python.exe 启动的进程在任务栏里仍可能显示
    Python 自带图标；显式设置 AppUserModelID 后，任务栏会按窗口图标显示。
    """
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "com.blender.manager.v1")
    except Exception:
        pass


def _install_excepthook() -> None:
    def hook(exc_type, exc_value, exc_tb):
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        try:
            log = ROOT / "crash.log"
            with open(log, "a", encoding="utf-8") as handle:
                handle.write("\n" + text)
        except Exception:
            pass
        try:
            QMessageBox.critical(None, "程序异常", text[-2500:])
        except Exception:
            pass
    sys.excepthook = hook


def main() -> None:
    _install_excepthook()
    _set_app_user_model_id()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("BlenderManagerCN")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    # 先设置应用级图标，保证窗口、任务栏与对话框都使用内置 Blender 图标
    from app.ui.wallpaper import make_app_icon
    app.setWindowIcon(make_app_icon())
    # 载入 Qt 自带的中文翻译，让颜色选择器等标准对话框显示中文
    translator = QTranslator(app)
    if translator.load("qtbase_zh_CN",
                       QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(translator)
        app.qt_translator = translator  # 保持引用，避免被回收
    from app.ui.main_window import MainWindow
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
