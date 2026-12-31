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
from app.services import diagnostics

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
        diagnostics.error("未处理的界面异常", text)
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


def self_check():
    import os
    import tempfile
    from app import config
    from app.core import live_bridge
    from app.models import BlenderVersion
    with tempfile.TemporaryDirectory(prefix="bm_check_") as root:
        os.environ["APPDATA"] = root
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        base = Path(root)
        config.app_base_dir = lambda: base
        (base / "portable.flag").touch()
        version = BlenderVersion("4.5", str(base / "blender.exe"), scripts_dir=str(base / "scripts"))
        for _ in range(2):
            if not live_bridge.install(version)[0] or live_bridge.bridge_path(version).read_text("utf-8") != live_bridge.bridge_source():
                raise RuntimeError("桥接检查失败")
        app = QApplication(["check"])
        from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
        from PySide6.QtGui import QImageReader
        if not QTranslator().load("qtbase_zh_CN", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
            raise RuntimeError("缺少 Qt 中文翻译")
        if not {b"jpeg", b"gif", b"webp", b"png"} <= {bytes(fmt) for fmt in QImageReader.supportedImageFormats()}:
            raise RuntimeError("壁纸解码组件缺失")
        player = QMediaPlayer(app)
        player.setVideoSink(QVideoSink(player))
        if not player.isAvailable():
            raise RuntimeError("视频后端不可用")
        diagnostics.start()
        from app.ui.wallpaper import make_app_icon
        app.setWindowIcon(make_app_icon())
        if app.windowIcon().pixmap(32, 32).isNull():
            raise RuntimeError("默认图标缺失")
        diagnostics.watch(app)
        from app.ui.main_window import MainWindow
        w = MainWindow()
        if w.store.path.parent != base / "data":
            raise RuntimeError("数据目录错误")
        w.resize(1100, 715)
        w.show()
        for index in range(len(w.pages)):
            w.nav.setCurrentRow(index)
            app.processEvents()
        from app.ui.workbench import Workbench
        dialog = Workbench(w.ctx, w)
        dialog.show()
        if dialog.tabs.count() != 7:
            raise RuntimeError("工作台标签数量错误")
        for index in range(dialog.tabs.count()):
            if dialog.tabs.isTabEnabled(index):
                dialog.tabs.setCurrentIndex(index)
                app.processEvents()
        dialog.close()

        # 打包后也要实际走过线程调度、结果回收、落盘和界面收尾。
        # 临时目录里没有 blender.exe，八项均应快速返回异常。
        import time
        from app.models import AddonInfo
        w.store.update_settings({"confirm_before_test": False, "notify_on_test_finish": False})
        jobs = [(version, AddonInfo(str(i), f"missing_{i}", str(base / "missing.py")))
                for i in range(8)]
        if not w.run_tests(jobs):
            raise RuntimeError("无法启动批量自检")
        deadline = time.monotonic() + 10
        while w.test_service.running and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.01)
        if (w.test_service.running or w.task_active or len(w.store.tests) != 8
                or w.pages[4].records.rowCount() != 8
                or any("可执行文件不存在" not in r.message for r in w.store.tests)):
            raise RuntimeError("兼容性任务调度或结果回收错误")
        from app.ui.runtime_log import RuntimeLogDialog
        logs = RuntimeLogDialog(w)
        if "检测收尾完成" not in logs.viewer.toPlainText():
            raise RuntimeError("运行日志自检失败")
        logs.close()
        w.close()
        app.processEvents()
        diagnostics.stop()
        return 0


def main() -> None:
    if "--self-check" in sys.argv:
        try:
            code = self_check()
        except Exception:
            (ROOT / "self-check-error.log").write_text(traceback.format_exc(), "utf-8")
            code = 1
        sys.exit(code)
    diagnostics.start()
    _install_excepthook()
    import threading

    def thread_error(args):
        text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        diagnostics.error("后台线程未捕获异常", text)
    threading.excepthook = thread_error
    _set_app_user_model_id()
    app = QApplication(sys.argv)
    from app.ui.wallpaper import make_app_icon
    app.setWindowIcon(make_app_icon())
    diagnostics.watch(app)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("BlenderManagerCN")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    # 载入 Qt 自带的中文翻译，让颜色选择器等标准对话框显示中文
    translator = QTranslator(app)
    if translator.load("qtbase_zh_CN",
                       QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(translator)
        app.qt_translator = translator  # 保持引用，避免被回收
    from app.ui.main_window import MainWindow
    try:
        window = MainWindow()
        window.show()
        diagnostics.log("主窗口就绪")
        code = app.exec()
    except Exception:
        diagnostics.error("主窗口运行异常")
        raise
    finally:
        diagnostics.stop()
    sys.exit(code)


if __name__ == "__main__":
    main()
