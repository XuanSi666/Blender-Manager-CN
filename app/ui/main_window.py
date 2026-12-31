"""主窗口：侧边导航、顶部版本选择、页面调度、批量测试与通知。"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import sys
import time
from pathlib import Path
from typing import Iterable

from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QGuiApplication, QIcon, QPainter,
                           QPixmap, QRadialGradient)
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QListWidget, QMainWindow, QProgressBar,
                               QPushButton, QStackedWidget, QStatusBar, QSystemTrayIcon,
                               QVBoxLayout, QWidget)

from app.config import APP_NAME, APP_VERSION
from app.context import AppContext
from app.core import prefs_backup, winproc
from app.models import TestResult, format_time
from app.ui.message_box import QMessageBox
from app.services.database import Store
from app.services.diagnostics import log
from app.services.session_watch import SessionWatcher
from app.services.test_service import BatchTestService
from app.ui.pages.addons import AddonsPage
from app.ui.pages.backup import BackupPage
from app.ui.pages.compatibility import CompatibilityPage
from app.ui.pages.install import InstallPage
from app.ui.pages.overview import OverviewPage
from app.ui.pages.settings import SettingsPage
from app.ui.pages.versions import VersionsPage
from app.ui.theme import BASE, DEFAULT_THEME, background_color, stylesheet
from app.ui.version_bar import VersionBar
from app.ui.wallpaper import WallpaperEngine, make_app_icon
from app.ui.window_effects import apply_window_effects
from app.ui.widgets import (TextDialog, nav_icon, refresh_rounded_clips,
                            set_version_chip_radius, set_version_popup_opacity)

NAV_ITEMS = ["首页", "Blender 版本", "插件管理", "插件安装", "多版本检测", "备份与迁移", "设置中心"]
NAV_ICONS = ["home", "versions", "addons", "install", "matrix", "backup", "settings"]



class Backdrop(QWidget):
    """主窗口底层：绘制壁纸（视频 / 动图 / 图片）或深空玻璃环境光。

    壁纸存在时优先绘制壁纸，再叠一层暗化蒙版保证文字可读；没有壁纸时
    沿用原来的纯色 / 玻璃径向环境光，视觉与旧版完全一致。
    """

    def __init__(self):
        super().__init__()
        self.setObjectName("backdrop")
        # 背景层始终铺满整块并自行完成全部绘制，声明不透明可避免缩放时
        # Qt 先擦除背景造成的一帧空白/闪烁。
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self._theme = DEFAULT_THEME
        self._bg = QColor("#0d1422")
        self._alpha = 1.0
        self._effects = True   # 玻璃效果总开关：关闭后只保留深蓝底色
        self.wallpaper: WallpaperEngine | None = None
        self._darkness = 0.35   # 0~1，盖在壁纸上的暗化蒙版透明度
        self._blur = 0.0        # 0~1，缩放虚化强度
        self._scaled_cache: tuple[tuple, QPixmap] | None = None
        # 实时缩放窗口时用快速缩放并跳过壁纸帧刷新，避免每帧平滑缩放造成卡顿
        self._live_resize = False
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(120)
        self._resize_timer.timeout.connect(self._end_live_resize)

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._live_resize = True
        self._resize_timer.start()
        super().resizeEvent(event)

    def _end_live_resize(self) -> None:
        self._live_resize = False
        self._scaled_cache = None
        self.update()

    def set_theme(self, theme: str, bg: str | None = None, alpha: float = 1.0,
                  effects: bool = True) -> None:
        # 只保留深空玻璃；旧主题名同样按玻璃处理，避免访问已删除的配色表。
        self._theme = "glass"
        self._bg = QColor(bg or BASE["glass"]["bg"])
        self._alpha = max(0.0, min(1.0, float(alpha)))
        self._effects = bool(effects)
        self._scaled_cache = None
        self.update()

    def set_wallpaper(self, engine: WallpaperEngine | None) -> None:
        if self.wallpaper is not None:
            try:
                self.wallpaper.frameChanged.disconnect(self._on_wallpaper_frame)
            except Exception:
                pass
        self.wallpaper = engine
        if engine is not None:
            engine.frameChanged.connect(self._on_wallpaper_frame)
        self._scaled_cache = None
        self.update()

    def _on_wallpaper_frame(self) -> None:
        # 拖动缩放期间暂停壁纸帧刷新，交给结束后的合并重绘
        if not self._live_resize:
            self.update()

    def set_wallpaper_effect(self, darkness: float = 0.35, blur: float = 0.0) -> None:
        self._darkness = max(0.0, min(1.0, float(darkness)))
        self._blur = max(0.0, min(1.0, float(blur)))
        self._scaled_cache = None
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect()
        if self.wallpaper is not None and self.wallpaper.is_active():
            self._paint_wallpaper(painter, rect)
            return
        # 深空玻璃底色：始终保留深蓝色基调，玻璃效果关闭时只是不再叠加环境光
        base = QColor(self._bg)
        base.setAlphaF(1.0)
        painter.fillRect(rect, base)
        if self._effects:
            self._paint_glass_glow(painter, rect, self._alpha)

    # ---------- 内部绘制 ----------
    def _paint_wallpaper(self, painter: QPainter, rect) -> None:
        pixmap = self.wallpaper.current_pixmap()
        if pixmap.isNull() or rect.width() <= 0 or rect.height() <= 0:
            painter.fillRect(rect, self._bg)
            return
        # 缩放裁剪铺满；blur>0 时先缩小再放大，用双线性得到柔和虚化。
        # 缩放结果按（尺寸 + 壁纸帧 + 模糊度）缓存，重复绘制不再重复缩放；
        # 拖动窗口期间改用快速缩放并跳过两遍模糊，保证缩放跟手。
        target = rect.size()
        cache_key = (target.width(), target.height(), pixmap.cacheKey(),
                     round(self._blur, 3), self._live_resize)
        if self._scaled_cache is not None and self._scaled_cache[0] == cache_key:
            scaled = self._scaled_cache[1]
        else:
            if self._live_resize:
                scaled = pixmap.scaled(target, Qt.KeepAspectRatioByExpanding,
                                       Qt.FastTransformation)
            elif self._blur > 0.02:
                shrink = max(0.08, 1.0 - self._blur * 0.92)
                small = pixmap.scaled(
                    max(1, int(target.width() * shrink)),
                    max(1, int(target.height() * shrink)),
                    Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                scaled = small.scaled(target, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            else:
                scaled = pixmap.scaled(target, Qt.KeepAspectRatioByExpanding,
                                       Qt.SmoothTransformation)
            self._scaled_cache = (cache_key, scaled)
        x = (rect.width() - scaled.width()) // 2
        y = (rect.height() - scaled.height()) // 2
        painter.drawPixmap(x, y, scaled)
        # 暗化蒙版：保证半透明面板上的文字依旧清晰
        if self._darkness > 0.001:
            overlay = QColor(0, 0, 0)
            overlay.setAlphaF(self._darkness)
            painter.fillRect(rect, overlay)
        # 很淡的顶部提亮，让玻璃顶栏仍有一点层次
        if self._effects:
            top = QRadialGradient(rect.width() * 0.5, 0, rect.width() * 0.6)
            top.setColorAt(0.0, QColor(120, 180, 255, int(18 * (1.0 - self._darkness))))
            top.setColorAt(1.0, QColor(120, 180, 255, 0))
            painter.fillRect(rect, top)

    @staticmethod
    def _paint_glass_glow(painter: QPainter, rect, factor: float) -> None:
        width = max(1, rect.width())
        height = max(1, rect.height())
        radius = max(width, height)

        # 左上主环境光：柔和的蓝色光斑
        glow = QRadialGradient(width * 0.22, -height * 0.05, radius * 0.9)
        glow.setColorAt(0.0, QColor(85, 169, 255, int(108 * factor)))
        glow.setColorAt(0.42, QColor(85, 169, 255, int(38 * factor)))
        glow.setColorAt(1.0, QColor(85, 169, 255, 0))
        painter.fillRect(rect, glow)

        # 右下辅助光：青色，和强调色 #42D6CF 呼应
        teal = QRadialGradient(width * 0.98, height * 1.02, radius * 0.72)
        teal.setColorAt(0.0, QColor(66, 214, 207, int(50 * factor)))
        teal.setColorAt(1.0, QColor(66, 214, 207, 0))
        painter.fillRect(rect, teal)

        # 顶部中间再补一层很淡的提亮，让顶栏玻璃更有层次
        top = QRadialGradient(width * 0.62, 0, width * 0.6)
        top.setColorAt(0.0, QColor(120, 180, 255, int(30 * factor)))
        top.setColorAt(1.0, QColor(120, 180, 255, 0))
        painter.fillRect(rect, top)


class TitleBar(QFrame):
    """无边框窗口的自定义标题栏：拖动、双击最大化、最小化/最大化/关闭。"""

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self._window = window
        self.setObjectName("titlebar")
        self.setFixedHeight(40)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 8, 0)
        layout.setSpacing(8)
        self.logo = QLabel()
        self.logo.setObjectName("titlebarLogo")
        self.logo.setFixedSize(22, 22)
        self.logo.setAlignment(Qt.AlignCenter)
        title = QLabel(APP_NAME)
        title.setObjectName("windowTitle")
        version = QLabel(f"V{APP_VERSION}")
        version.setObjectName("windowVersion")
        layout.addWidget(self.logo)
        layout.addWidget(title)
        layout.addWidget(version)
        layout.addStretch()
        self.min_button = self._button("—", "最小化", window.showMinimized)
        self.max_button = self._button("□", "最大化", window.toggle_maximize)
        self.close_button = self._button("✕", "关闭", window.close, close=True)
        for button in (self.min_button, self.max_button, self.close_button):
            layout.addWidget(button)

    def _button(self, text: str, tip: str, slot, close: bool = False) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("winClose" if close else "winBtn")
        button.setToolTip(tip)
        button.setFixedSize(34, 26)
        button.setCursor(Qt.PointingHandCursor)
        button.clicked.connect(slot)
        return button

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self._window.windowHandle():
            self._window.windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._window.toggle_maximize()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.store = Store()
        self._handle_corrupt_database()
        self._migrate_theme()
        set_version_chip_radius(self.store.settings.get("version_chip_radius", 8))
        self.ctx = AppContext(self.store)
        # 管家启动 Blender 的会话跟踪：退出后按需自动保存偏好与插件状态快照
        self.session_watcher = SessionWatcher(self.ctx)
        # 每次启动都执行一次保留策略，避免长期不开 Blender 时旧快照一直留着
        try:
            keep = int(self.store.settings.get("prefs_keep_count",
                                               prefs_backup.DEFAULT_KEEP) or 0)
            prefs_backup.apply_retention(self.store, keep)
        except Exception:
            pass
        self.test_service: BatchTestService | None = None
        self._test_token: int | None = None
        self._tray: QSystemTrayIcon | None = None
        self.wallpaper: WallpaperEngine | None = None
        self._applied_wallpaper: tuple[str, int, int] = ("", -1, -1)
        self._window_away = False
        self._applied_icon: str | None = None
        self.setWindowTitle(f"{APP_NAME} V{APP_VERSION}")
        self.setWindowIcon(make_app_icon())
        # 无边框 + 不透明窗口：玻璃面板的半透明效果由内部 Backdrop 统一绘制。
        # 之前整窗透明（WA_TranslucentBackground）在拖动缩放时每次都要经过 DWM 合成，
        # 容易出现黑边/闪动；改为不透明窗口后由 Qt 自己合成，缩放稳定很多。
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, False)
        self.resize(2330, 1540)
        # 最小尺寸：900×640。侧栏固定内容约需 610 高，再小会把底部信息挤到导航上
        self.setMinimumSize(900, 640)
        # 目标窗口为 2330×1540 物理像素；按屏幕缩放比例换算成 Qt 逻辑尺寸并居中
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            ratio = screen.devicePixelRatio() or 1.0
            target_w = min(2330, int(available.width() * ratio))
            target_h = min(1540, int(available.height() * ratio))
            width = max(900, int(round(target_w / ratio)))
            height = max(640, int(round(target_h / ratio)))
            self.resize(width, height)
            self.move(available.x() + (available.width() - width) // 2,
                      available.y() + (available.height() - height) // 2)
        self._build_ui()
        # 壁纸引擎挂在背景层上，新帧到达时触发背景重绘
        self.wallpaper = WallpaperEngine(self)
        self.backdrop.set_wallpaper(self.wallpaper)
        self._apply_theme()
        self._apply_wallpaper()
        self._reload_app_icon()
        self._wallpaper_suspended = False
        self._update_wallpaper_playback_settings()
        self._update_wallpaper_pause_reasons()
        self._blender_watch = QTimer(self)
        self._blender_watch.setInterval(5000)
        self._blender_watch.timeout.connect(self._check_blender_running)
        self._blender_watch.start()
        app = QApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(self._on_application_state_changed)
        self.sync_version_combo()
        self._setup_tray()
        self.ctx.statusMessage.connect(self._status)
        self.ctx.settingsChanged.connect(self._on_global_settings)
        self.session_watcher.statusMessage.connect(self._status)

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        # 底层用自绘背景承载蓝色环境光，半透明面板才能透出层次
        central = Backdrop()
        self.backdrop = central
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.titlebar = TitleBar(self)
        root.addWidget(self.titlebar)

        body = QWidget()
        outer = QHBoxLayout(body)
        # 左侧栏与右侧卡片上下留出相同间距，使侧栏边框与右侧卡片齐平
        outer.setContentsMargins(14, 16, 0, 18)
        outer.setSpacing(0)
        root.addWidget(body, 1)

        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(224)
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(18, 22, 18, 16)
        logo_row = QHBoxLayout()
        logo_row.setContentsMargins(0, 0, 0, 0)
        logo_row.setSpacing(8)
        self.sidebar_logo = QLabel()
        self.sidebar_logo.setFixedSize(28, 28)
        self.sidebar_logo.setAlignment(Qt.AlignCenter)
        logo_row.addWidget(self.sidebar_logo)
        logo = QLabel(APP_NAME)
        logo.setObjectName("logo")
        logo_row.addWidget(logo)
        logo_row.addStretch()
        side_layout.addLayout(logo_row)
        subtitle = QLabel("多版本 · 插件 · 兼容性")
        subtitle.setObjectName("muted")
        side_layout.addWidget(subtitle)
        side_layout.addSpacing(24)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setIconSize(QSize(18, 18))
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        for index, item in enumerate(NAV_ITEMS):
            self.nav.addItem(item)
            nav_item = self.nav.item(self.nav.count() - 1)
            nav_item.setIcon(nav_icon(NAV_ICONS[index]))
            nav_item.setSizeHint(QSize(0, 46))
        self.nav.currentRowChanged.connect(self.switch_page)
        self.nav.setFixedHeight(46 * len(NAV_ITEMS) + 2)
        side_layout.addWidget(self.nav)
        side_layout.addStretch()
        storage_title = QLabel("本地数据存储")
        storage_title.setObjectName("muted")
        self.storage_label = QLabel(str(self.store.path.parent))
        self.storage_label.setObjectName("muted")
        self.storage_label.setWordWrap(True)
        version_label = QLabel(f"V{APP_VERSION} · 完全本地运行")
        version_label.setObjectName("muted")
        side_layout.addWidget(storage_title)
        side_layout.addWidget(self.storage_label)
        side_layout.addSpacing(8)
        side_layout.addWidget(version_label)
        # 左下角备注：说明开发方式与使用授权
        side_note = QLabel("AI 辅助设计开发\n开源免费 · 严禁任何形式获利")
        side_note.setObjectName("muted")
        side_note.setWordWrap(True)
        side_note.setToolTip("本软件由 AI 辅助设计开发，开源免费，禁止任何形式的获利行为。")
        side_note.setStyleSheet("font-size:8.5pt;")
        side_layout.addSpacing(10)
        side_layout.addWidget(side_note)
        outer.addWidget(side)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(24, 16, 24, 18)
        right_layout.setSpacing(12)
        # 顶栏做成玻璃面板：标题、版本选择与刷新按钮共用一块半透明区域
        top_bar = QFrame()
        top_bar.setObjectName("topbar")
        top = QHBoxLayout(top_bar)
        top.setContentsMargins(16, 8, 16, 8)
        top.setSpacing(10)
        self.page_title = QLabel("首页")
        self.page_title.setObjectName("pageTitle")
        top.addWidget(self.page_title)
        top.addStretch()
        self.workbench_button = QPushButton("工作台")
        self.workbench_button.setToolTip("插件方案、回收站、版本回退、诊断、环境包与官方版本")
        self.workbench_button.clicked.connect(self.open_workbench)
        top.addWidget(self.workbench_button)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setObjectName("ghost")
        self.refresh_button.clicked.connect(self.refresh_current)
        top.addWidget(self.refresh_button)
        right_layout.addWidget(top_bar)

        # 版本卡片栏与页面区域：按设置放在上方 / 右侧 / 底部
        self.work = QWidget()
        self.work_grid = QGridLayout(self.work)
        self.work_grid.setContentsMargins(0, 0, 0, 0)
        self.work_grid.setSpacing(10)
        self.stack = QStackedWidget()
        self.work_grid.addWidget(self.stack, 0, 0)
        right_layout.addWidget(self.work, 1)
        outer.addWidget(right, 1)

        self.pages = [
            OverviewPage(self.ctx, self),
            VersionsPage(self.ctx, self),
            AddonsPage(self.ctx, self),
            InstallPage(self.ctx, self),
            CompatibilityPage(self.ctx, self),
            BackupPage(self.ctx, self),
            SettingsPage(self.ctx, self),
        ]
        for page in self.pages:
            self.stack.addWidget(page)
        self.version_bar = VersionBar(self.ctx, self)
        self.apply_version_bar_position()
        self.nav.setCurrentRow(0)

        self.progress = QProgressBar()
        self.progress.setFixedWidth(200)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        # 底部状态栏放在背景层内部（而不是 QMainWindow 自带的状态栏），
        # 这样状态栏区域同样是半透明的，底部也能透出视频壁纸。
        self.status = QStatusBar()
        self.status.setSizeGripEnabled(False)
        self.status.addPermanentWidget(self.progress)
        # 底部常驻备注：AI 辅助设计、开源免费、禁止获利
        status_note = QLabel("本软件由 AI 辅助设计开发 · 开源免费 · 禁止任何形式的获利行为")
        status_note.setObjectName("muted")
        status_note.setStyleSheet("font-size:8.5pt; padding-right:28px;")
        status_note.setToolTip("本软件由 AI 辅助设计开发，开源免费，禁止任何形式的获利行为。")
        self.status.addPermanentWidget(status_note)
        # 底部只用一个文字区域：QStatusBar 的常驻消息。
        # 之前 busy_label + showMessage 双通道会把同一句话显示两遍。
        self.status.showMessage("就绪")
        root.addWidget(self.status)

        self._task_token = 0
        self._task_active = False
        self._task_title = ""
        self._task_label = ""
        self._task_done = 0
        self._task_total = 0
        self._task_started = 0.0
        self._task_timeout = 0.0
        self._pending_status = ""
        self._legacy_token = 0
        self._task_watchdog = QTimer(self)
        self._task_watchdog.setInterval(1000)
        self._task_watchdog.timeout.connect(self._check_task_timeout)
        self._task_watchdog.start()

    def statusBar(self) -> QStatusBar:  # noqa: N802
        """改用放在背景层里的自定义状态栏，保证底部区域同样透出壁纸。"""
        status = getattr(self, "status", None)
        if status is not None:
            return status
        return super().statusBar()

    def _setup_tray(self) -> None:
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray = QSystemTrayIcon(self.windowIcon(), self)
            self._tray.setToolTip(APP_NAME)
            self._tray.show()

    def _handle_corrupt_database(self) -> None:
        """数据库损坏时提示用户并选择恢复方式；原始文件始终保留。"""
        if not self.store.database_corrupt:
            return
        backups = self.store.candidate_backups()
        base = self.store.load_error
        if backups:
            listed = "\n".join(f"· {path}" for path in backups[:5])
            answer = QMessageBox.question(
                self, "数据库文件损坏",
                f"{base}\n\n检测到可用备份：\n{listed}\n\n"
                "是否从最新备份恢复数据库？\n"
                "选择“是”：从备份恢复（损坏文件仍保留）。\n"
                "选择“否”：保留损坏文件并新建空数据库。")
            ok, message = self.store.resolve_corrupt(use_backup=(answer == QMessageBox.Yes))
        else:
            QMessageBox.warning(
                self, "数据库文件损坏",
                f"{base}\n\n未找到可用的数据库备份。为避免覆盖原始文件，"
                "程序将保留损坏文件并新建空数据库。")
            ok, message = self.store.resolve_corrupt(use_backup=False)
        if not ok:
            QMessageBox.warning(self, "数据库未恢复", message)

    def _migrate_theme(self) -> None:
        """旧配置兼容：其它主题名统一迁移为深空玻璃。

        只修改 theme 字段，壁纸、图标、透明度、自定义颜色等个性化设置全部保留，
        不重置配置，也不改动数据库结构。
        """
        settings = self.store.settings
        if str(settings.get("theme", "glass") or "glass") == "glass":
            return
        self.store.update_settings({"theme": "glass", "glass_theme_upgraded": True})

    def _apply_theme(self) -> None:
        settings = self.ctx.store.settings

        def number(key: str, default: int, low: int, high: int) -> int:
            try:
                value = int(settings.get(key, default))
            except (TypeError, ValueError):
                value = default
            return max(low, min(high, value))

        # 玻璃不透明度仍使用稳定默认值；卡片不透明度在设置中心以
        # “卡片列表透明度”统一调节，作用于全软件的数据卡片与分组面板。
        opacity = number("glass_opacity", 72, 20, 100)
        card_opacity = number("card_opacity", 55, 8, 100)
        liquid = bool(settings.get("liquid_glass", True))
        edge_highlight = number("edge_highlight", 60, 0, 100)
        card_radius = number("card_radius", 12, 0, 24)
        input_radius = number("input_radius", 8, 0, 20)
        dropdown_radius = number("dropdown_radius", 10, 0, 20)
        border_opacity = number("border_opacity", 55, 0, 100)
        popup_opacity = number("version_popup_opacity", 88, 20, 100)
        chip_radius = number("version_chip_radius", 8, 0, 24)
        set_version_chip_radius(chip_radius)
        set_version_popup_opacity(popup_opacity)
        custom_bg = str(settings.get("custom_bg") or "") or None
        custom_border = str(settings.get("custom_border") or "") or None
        window_bg = background_color(custom_bg).name()
        # 始终使用深空玻璃；玻璃效果开关只影响高光 / 渐变 / 反射
        window_alpha = 0.15 + 0.80 * (opacity / 100.0)
        self.backdrop.set_theme("glass", window_bg, window_alpha, effects=liquid)
        # Windows 11 上使用原生深色标题栏 / 圆角 / Mica；Windows 10 静默回退
        apply_window_effects(self, True)
        app = QApplication.instance()
        if app:
            app.setStyleSheet(stylesheet(
                "glass", opacity, liquid, custom_bg, custom_border, card_opacity,
                edge_highlight, card_radius, input_radius, dropdown_radius,
                border_opacity, popup_opacity, chip_radius))
            # 全局圆角变化后同步裁剪表格 / 列表，避免直角色块露出
            refresh_rounded_clips(self)

    # ---------- 全局设置联动 ----------
    def _on_global_settings(self) -> None:
        """设置变更时统一刷新主题、壁纸、图标与版本栏位置。"""
        self._apply_theme()
        self.apply_version_bar_position()
        self._apply_wallpaper()
        self._update_away_pause()
        self._reload_app_icon()

    def _apply_wallpaper(self) -> None:
        """只在壁纸素材或视觉效果改变时重设背景，播放参数单独热更新。"""
        if self.wallpaper is None:
            return
        self._update_wallpaper_playback_settings()
        settings = self.ctx.store.settings
        path = str(settings.get("wallpaper_path") or "")
        try:
            darkness = int(settings.get("wallpaper_darkness", 35))
        except (TypeError, ValueError):
            darkness = 35
        try:
            blur = int(settings.get("wallpaper_blur", 0) or 0)
        except (TypeError, ValueError):
            blur = 0
        darkness = max(0, min(100, darkness))
        blur = max(0, min(100, blur))
        key = (path, darkness, blur)
        if key != self._applied_wallpaper:
            self._applied_wallpaper = key
            self.apply_wallpaper(path=path, darkness=darkness, blur=blur, persist=False)
        self._update_wallpaper_pause_reasons()

    def _update_wallpaper_playback_settings(self) -> None:
        if self.wallpaper is None:
            return
        settings = self.ctx.store.settings
        self.wallpaper.apply_playback_settings(
            refresh_rate=settings.get("wallpaper_refresh_rate", 20),
            muted=settings.get("wallpaper_muted", True),
            volume=settings.get("wallpaper_volume", 50),
            speed=settings.get("wallpaper_speed", 1.0),
        )

    def _update_wallpaper_pause_reasons(self, blender_running: bool | None = None) -> None:
        if self.wallpaper is None:
            return
        settings = self.ctx.store.settings
        if blender_running is None:
            blender_running = (bool(winproc.running_processes("blender.exe"))
                               if settings.get("wallpaper_pause_blender", True) else False)
        self._wallpaper_suspended = bool(settings.get("wallpaper_pause_blender", True)
                                         and blender_running)
        self.wallpaper.set_pause_reason("blender", self._wallpaper_suspended)
        self.wallpaper.set_pause_reason(
            "away", bool(settings.get("wallpaper_pause_when_away", False)
                         and self._window_away))

    def apply_wallpaper(self, path: str | None = None, darkness: int | None = None,
                        blur: int | None = None, persist: bool = False) -> None:
        """应用壁纸（供对话框实时预览调用）。

        persist=True 时把参数写回 manager.json；仅预览时传 False。
        path 传空串表示清除壁纸。
        """
        if self.wallpaper is None:
            return
        if path is not None:
            path = str(path or "")
            if path:
                self.wallpaper.set_wallpaper(path)
            else:
                self.wallpaper.clear()
            self._update_wallpaper_playback_settings()
            self._update_wallpaper_pause_reasons()
        settings = self.ctx.store.settings
        if darkness is None:
            darkness = int(settings.get("wallpaper_darkness", 35))
        if blur is None:
            blur = int(settings.get("wallpaper_blur", 0) or 0)
        self.backdrop.set_wallpaper_effect(darkness / 100.0, blur / 100.0)
        if persist:
            self.ctx.store.update_settings({
                "wallpaper_path": path if path is not None
                else str(settings.get("wallpaper_path") or ""),
                "wallpaper_darkness": int(darkness),
                "wallpaper_blur": int(blur),
            })
            self._applied_wallpaper = (
                str(self.ctx.store.settings.get("wallpaper_path") or ""),
                int(darkness), int(blur))
            self.ctx.settingsChanged.emit()

    def _check_blender_running(self) -> None:
        if self.wallpaper is None:
            return
        settings = self.ctx.store.settings
        if not settings.get("wallpaper_pause_blender", True):
            self.wallpaper.set_pause_reason("blender", False)
            self._wallpaper_suspended = False
            return
        try:
            running = bool(winproc.running_processes("blender.exe"))
        except Exception:
            return
        previous = self._wallpaper_suspended
        self._update_wallpaper_pause_reasons(running)
        if running and not previous:
            self.statusBar().showMessage(
                "检测到 Blender 正在运行，已暂停壁纸以节省系统资源", 6000)
        elif not running and previous:
            self.statusBar().showMessage("Blender 已退出，壁纸已恢复", 4000)

    def clear_wallpaper(self, persist: bool = False) -> None:
        if self.wallpaper is not None:
            self.wallpaper.clear()
            self._wallpaper_suspended = False
        if persist:
            self.ctx.store.update_settings({"wallpaper_path": ""})
            self._applied_wallpaper = ("", self._applied_wallpaper[1],
                                       self._applied_wallpaper[2])
            self.ctx.settingsChanged.emit()

    def _reload_app_icon(self) -> None:
        """从设置读取自定义图标并应用到窗口 / 任务栏 / 托盘 / 标题栏。"""
        settings = self.ctx.store.settings
        path = str(settings.get("app_icon_path") or "")
        if path == self._applied_icon:
            return
        self._applied_icon = path
        self._apply_icon(path)

    def _apply_icon(self, path: str) -> None:
        icon = make_app_icon(path)
        self.setWindowIcon(icon)
        app = QApplication.instance()
        if app is not None:
            app.setWindowIcon(icon)
        if self._tray is not None:
            self._tray.setIcon(icon)
        for label in (self.titlebar.logo, self.sidebar_logo):
            label.setPixmap(icon.pixmap(label.size(), label.devicePixelRatioF()))
        if app is not None:
            for dialog in app.topLevelWidgets():
                if hasattr(dialog, "set_brand_icon"):
                    dialog.set_brand_icon(icon)
            for label in self.findChildren(QLabel, "pvBrand"):
                label.setPixmap(icon.pixmap(label.size(), label.devicePixelRatioF()))

    def apply_app_icon(self, path: str, persist: bool = False) -> None:
        """应用软件图标（供对话框预览 / 确认调用）。"""
        self._applied_icon = path
        self._apply_icon(path)
        if persist:
            self.ctx.store.update_settings({"app_icon_path": str(path or "")})
            self.ctx.settingsChanged.emit()

    # ---------- 无边框窗口 ----------
    def toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        if hasattr(self, "titlebar"):
            self.titlebar.max_button.setText("❐" if self.isMaximized() else "□")

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange and hasattr(self, "titlebar"):
            self.titlebar.max_button.setText("❐" if self.isMaximized() else "□")
            self._update_away_pause()
        elif event.type() in (QEvent.WindowActivate, QEvent.WindowDeactivate):
            QTimer.singleShot(0, self._update_away_pause)

    def _on_application_state_changed(self, state: Qt.ApplicationState) -> None:
        # QApplication 的状态变化比窗口事件更可靠，能覆盖切到其他进程的场景。
        if state == Qt.ApplicationActive:
            QTimer.singleShot(0, self._update_away_pause)
        else:
            QTimer.singleShot(0, self._update_away_pause)

    def _update_away_pause(self) -> None:
        if self.wallpaper is None:
            return
        active = QApplication.activeWindow()
        own_window = active is not None and active.isVisible()
        away = self.isMinimized() or not self.isVisible() or not own_window
        self._window_away = away
        enabled = bool(self.ctx.store.settings.get("wallpaper_pause_when_away", False))
        self.wallpaper.set_pause_reason("away", enabled and away)

    def nativeEvent(self, event_type, message):  # noqa: N802
        # 无边框窗口自己处理四边/四角拖拽缩放，保留系统级缩放手感
        if sys.platform.startswith("win") and event_type == b"windows_generic_MSG":
            try:
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == 0x0084 and not self.isMaximized():
                    hit = self._resize_hit_test(msg.lParam)
                    if hit is not None:
                        return True, hit
            except Exception:
                pass
        return super().nativeEvent(event_type, message)

    def _resize_hit_test(self, lparam: int) -> int | None:
        x = ctypes.c_short(lparam & 0xFFFF).value
        y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
        hwnd = int(self.winId())
        point = ctypes.wintypes.POINT(x, y)
        ctypes.windll.user32.ScreenToClient(hwnd, ctypes.byref(point))
        rect = ctypes.wintypes.RECT()
        ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(rect))
        border = max(4, int(6 * self.devicePixelRatioF()))
        left = point.x < border
        right = point.x >= rect.right - border
        top = point.y < border
        bottom = point.y >= rect.bottom - border
        if top and left:
            return 13   # HTTOPLEFT
        if top and right:
            return 14   # HTTOPRIGHT
        if bottom and left:
            return 16   # HTBOTTOMLEFT
        if bottom and right:
            return 17   # HTBOTTOMRIGHT
        if left:
            return 10   # HTLEFT
        if right:
            return 11   # HTRIGHT
        if top:
            return 12   # HTTOP
        if bottom:
            return 15   # HTBOTTOM
        return None

    # ---------- 版本 ----------
    def sync_version_combo(self) -> None:
        """兼容旧调用：刷新任务栏式版本卡片栏与存储路径。"""
        bar = getattr(self, "version_bar", None)
        if bar is not None:
            bar.refresh()
        self.storage_label.setText(str(self.store.path.parent))
        self._update_storage_label()

    def apply_version_bar_position(self) -> None:
        """按设置把版本卡片栏放到上方 / 右侧 / 底部。"""
        if not hasattr(self, "version_bar") or not hasattr(self, "work_grid"):
            return
        position = str(self.store.settings.get("version_bar_position", "top") or "top")
        self.version_bar.set_position(position)
        self._place_version_bar()

    def _place_version_bar(self) -> None:
        grid = self.work_grid
        for widget in (self.stack, self.version_bar):
            grid.removeWidget(widget)
        for row in range(3):
            grid.setRowStretch(row, 0)
        for column in range(3):
            grid.setColumnStretch(column, 0)
        position = self.version_bar.position
        if position == "bottom":
            grid.addWidget(self.stack, 0, 0)
            grid.addWidget(self.version_bar, 1, 0)
            grid.setRowStretch(0, 1)
        elif position == "right":
            grid.addWidget(self.stack, 0, 0)
            grid.addWidget(self.version_bar, 0, 1)
            grid.setColumnStretch(0, 1)
        else:
            grid.addWidget(self.version_bar, 0, 0)
            grid.addWidget(self.stack, 1, 0)
            grid.setRowStretch(1, 1)

    def launch_version(self, exe: str | None = None) -> None:
        """启动指定版本；使用统计由会话跟踪统一记录。"""
        target = str(exe or self.ctx.current_version_exe or "")
        version = self.store.find_version(target) if target else None
        if version is None:
            version = self.ctx.current_version()
        if version is None:
            QMessageBox.information(self, "没有 Blender", "请先在“Blender 版本”页添加版本。")
            return
        if not Path(version.exe).exists():
            QMessageBox.warning(self, "启动失败", f"可执行文件不存在：\n{version.exe}")
            return
        if (self.ctx.current_version_exe or "").lower() != version.exe.lower():
            self.ctx.set_current_version(version.exe)
            self.sync_version_combo()
        try:
            self.session_watcher.launch(version)
            self.ctx.statusMessage.emit(
                f"已启动 Blender {version.version}（退出后自动检查并保存偏好设置变化）")
            self.ctx.versionsChanged.emit()
        except Exception as exc:
            QMessageBox.critical(self, "启动失败", str(exc))

    def _update_storage_label(self) -> None:
        full = str(self.store.path.parent)
        metrics = QFontMetrics(self.storage_label.font())
        elided = metrics.elidedText(full, Qt.ElideMiddle, 176)
        self.storage_label.setText(elided)
        self.storage_label.setToolTip(full)

    def open_workbench(self):
        from app.ui.workbench import Workbench
        if self._task_active or self.session_watcher.busy():
            QMessageBox.information(self, "请稍候", "请等待当前任务完成后再打开工作台。")
            return
        dialog = Workbench(self.ctx, self)
        dialog.exec()
        dialog.deleteLater()

    def refresh_current(self) -> None:
        self.ctx.invalidate_addons()
        version = self.ctx.current_version()
        if version:
            self.ctx.invalidate_enabled(version.exe)
        page = self.stack.currentWidget()
        if hasattr(page, "on_show"):
            page.on_show()
        self.ctx.addonsChanged.emit()

    def switch_page(self, index: int) -> None:
        if index < 0 or index >= len(self.pages):
            return
        # 程序内跳转时同步左侧导航高亮，避免页面变了、光标还停在旧菜单
        if self.nav.currentRow() != index:
            self.nav.blockSignals(True)
            self.nav.setCurrentRow(index)
            self.nav.blockSignals(False)
        log("切换页面", 页面=NAV_ITEMS[index])
        self.stack.setCurrentIndex(index)
        self.page_title.setText(NAV_ITEMS[index])
        # 版本卡片栏只在“Blender 版本”和“设置中心”以外的页面显示
        bar = getattr(self, "version_bar", None)
        if bar is not None:
            bar.setVisible(index not in (1, 6))
        page = self.pages[index]
        if hasattr(page, "on_show"):
            page.on_show()

    def open_settings_section(self, section: str) -> None:
        """切到设置中心并滚动到指定分组。"""
        self.switch_page(6)
        page = self.pages[6]
        if hasattr(page, "focus_group"):
            page.focus_group(section)

    # ---------- 测试调度 ----------
    def run_tests(self, tasks: list[tuple], title: str = "批量测试") -> bool:
        if not tasks:
            return False
        if self.pages[4].preparing or (self.test_service and self.test_service.running):
            QMessageBox.information(self, "测试进行中", "上一批测试尚未完成，请稍候。")
            return False
        settings = self.store.settings
        log("准备检测", 类型=title, 组合=len(tasks))
        if settings.get("confirm_before_test", True):
            versions = sorted({v.version for v, _ in tasks})
            text = (f"即将使用真实 Blender 后台进程测试 {len(tasks)} 个“插件 × 版本”组合。\n\n"
                    "测试会执行插件中的 Python 代码，可能读写文件或访问网络；"
                    "后台运行不等于安全沙箱。请只测试可信来源的插件。\n\n"
                    f"涉及版本：{', '.join(versions) or '—'}\n\n继续吗？")
            if QMessageBox.question(self, "测试安全提示", text) != QMessageBox.Yes:
                log("用户未确认检测")
                return False
        timeout = float(settings.get("test_timeout", 120) or 120)
        concurrency = int(settings.get("test_concurrency", 2) or 2)
        log_dir = settings.get("log_dir", "")
        if self.test_service is None:
            self.test_service = BatchTestService(self.store, self)
            self.test_service.progress.connect(self._test_progress)
            self.test_service.batchFinished.connect(self._test_finished)
        self._test_title = title
        self._test_token = self.begin_task(
            title, len(tasks), timeout=max(600.0, (timeout + 25) * len(tasks) + 300.0))
        if not self.test_service.start(tasks, timeout, log_dir, concurrency, trigger="batch"):
            self.fail_task(self._test_token, "测试任务未能启动")
            self._test_token = None
            QMessageBox.warning(self, "无法启动测试", "测试任务为空或调度失败。")
            return False
        self._status(f"{title}：已提交 {len(tasks)} 个任务")
        return True

    def _test_progress(self, done: int, total: int, label: str) -> None:
        token = getattr(self, "_test_token", None)
        if token is None:
            return
        self.pages[4].batch_progress(self._test_title, done, total, label)
        self.update_task(token, done=done, total=total, label=label, title=self._test_title)

    def _test_finished(self, summary: dict) -> None:
        token = getattr(self, "_test_token", None)
        self._test_token = None
        counts = summary.get("counts", {})
        cancelled = bool(summary.get("cancelled"))
        text = (f"测试已取消：完成 {summary.get('done', 0)}/{summary.get('total', 0)}"
                if cancelled else
                f"测试完成：成功 {counts.get('success', 0)}，失败 {counts.get('failed', 0)}，"
                f"异常 {counts.get('error', 0)}。")
        if summary.get("cleanup_warnings"):
            text += f" 其中 {summary['cleanup_warnings']} 项有收尾警告，详见测试记录。"
        if summary.get("error"):
            if summary.get("unsaved"):
                text += f" 有 {summary['unsaved']} 条记录未保存。"
            text += " " + summary["error"]
        text = f"{self._test_title} · {text}"
        log("检测界面收尾开始", 汇总=text)
        self.pages[4].batch_ended(text)
        self.end_task(token, message=text, failed=cancelled or bool(summary.get("error")))
        if summary.get("done"):
            log("分发检测结果")
            self.ctx.testsChanged.emit()
            log("检测结果分发完成")
        if summary.get("error"):
            QMessageBox.warning(self, "检测未完整保存或执行", text)
        if self.store.settings.get("notify_on_test_finish", True) and self._tray and not cancelled:
            log("托盘通知开始")
            self._tray.showMessage("兼容性测试完成", text, QSystemTrayIcon.Information, 6000)
            log("托盘通知返回")
        log("检测收尾完成")

    # ---------- 详情 ----------
    def show_test_detail(self, test: TestResult) -> None:
        rows = [
            ("插件", f"{test.addon_name}（{test.module}）"),
            ("插件版本", test.addon_version),
            ("插件类型", test.kind),
            ("Blender 版本", test.blender_version),
            ("可执行文件", test.exe),
            ("插件路径", test.addon_path),
            ("测试时间", format_time(test.tested_at)),
            ("测试结果", test.status_label),
            ("耗时", f"{test.duration_ms / 1000:.1f} 秒" if test.duration_ms else "—"),
            ("退出代码", str(test.exit_code if test.exit_code is not None else "—")),
            ("触发方式", test.trigger),
            ("检测说明", test.message or "—"),
            ("日志文件", test.log_path or "—"),
            ("结果有效性", test.stale_reason if test.stale else "有效"),
        ]
        log_text = ""
        if test.log_path and Path(test.log_path).exists():
            try:
                log_text = Path(test.log_path).read_text("utf-8", errors="replace")[:400_000]
            except Exception as exc:
                log_text = f"读取日志失败：{exc}"
        elif test.message:
            log_text = test.message
        self.show_text_dialog(f"测试详情 · {test.addon_name}", rows, long_text=log_text,
                              long_title="完整测试日志", log_path=test.log_path,
                              path_to_open=test.addon_path)

    def show_text_dialog(self, title: str, rows: Iterable[tuple[str, str]], long_text: str = "",
                         long_title: str = "详细内容", log_path: str = "", path_to_open: str = "") -> None:
        dialog = TextDialog(title, rows, long_text, long_title, log_path, path_to_open, self)
        dialog.exec()

    # ---------- 状态 / 后台任务 ----------
    # 统一任务状态机：每个任务拿一个 token，只有“当前 token”能改文字和进度，
    # 旧任务晚到的回调不会覆盖新任务，也不会把已经结束的任务状态留在界面上。

    def _default_task_timeout(self) -> float:
        try:
            base = float(self.store.settings.get("test_timeout", 120) or 120)
        except Exception:
            base = 120.0
        return max(300.0, base * 3)

    def begin_task(self, title: str, total: int = 0, timeout: float | None = None) -> int:
        self._task_token += 1
        token = self._task_token
        self._task_active = True
        self._task_title = (title or "任务").strip()
        log("任务开始", 编号=token, 任务=self._task_title, 总数=total)
        self._task_total = max(0, int(total or 0))
        self._task_label = ""
        self._task_done = 0
        self._task_started = time.time()
        self._task_timeout = float(timeout or self._default_task_timeout())
        self.progress.setVisible(True)
        if self._task_total > 0:
            self.progress.setRange(0, self._task_total)
            self.progress.setValue(0)
        else:
            self.progress.setRange(0, 0)
        self._render_task()
        return token

    def update_task(self, token: int, done: int | None = None, total: int | None = None,
                    label: str = "", title: str = "") -> None:
        if token is None or token != self._task_token:
            return
        if total is not None:
            self._task_total = max(0, int(total))
        if done is not None:
            self._task_done = max(0, int(done))
        if title:
            self._task_title = title.strip()
        if label:
            self._task_label = label.strip()
        if self._task_total > 0:
            if self.progress.maximum() != self._task_total:
                self.progress.setRange(0, self._task_total)
            self.progress.setValue(min(self._task_done, self._task_total))
        elif self.progress.maximum() != 0:
            self.progress.setRange(0, 0)
        self._render_task()

    def end_task(self, token: int | None, message: str = "", failed: bool = False) -> None:
        """结束任务。token 不匹配时直接忽略，避免旧任务清掉新任务的状态。"""
        if token is None:
            if self._task_active:
                # 没有 token 说明调用方已经结束过自己的任务，不能借机清掉别人的任务
                return
            self.statusBar().showMessage(message or "就绪", 8000 if message else 0)
            return
        if token != self._task_token:
            return
        log("任务结束", 编号=token, 任务=self._task_title, 失败=failed, 摘要=message)
        self._task_active = False
        self._task_title = ""
        self._task_label = ""
        self._task_done = 0
        self._task_total = 0
        self._task_started = 0.0
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        if message:
            self.statusBar().showMessage(message, 12000 if failed else 8000)
            self._pending_status = ""
        elif self._pending_status:
            self.statusBar().showMessage(self._pending_status, 8000)
            self._pending_status = ""
        else:
            self.statusBar().showMessage("就绪")

    def fail_task(self, token: int | None, message: str = "任务失败") -> None:
        self.end_task(token, message=message, failed=True)

    def task_is_current(self, token: int | None) -> bool:
        return token is not None and token == self._task_token and self._task_active

    @property
    def task_active(self) -> bool:
        return self._task_active

    def _render_task(self) -> None:
        parts = []
        if self._task_total > 0:
            parts.append(f"{self._task_title} {self._task_done}/{self._task_total}")
        else:
            parts.append(self._task_title)
        label = getattr(self, "_task_label", "")
        if label and label not in (self._task_title, "处理完成"):
            parts.append(label)
        self.statusBar().showMessage(" · ".join(p for p in parts if p))

    def _check_task_timeout(self) -> None:
        if not self._task_active or not self._task_timeout:
            return
        elapsed = time.time() - self._task_started
        if elapsed > self._task_timeout:
            if self._task_token == self._test_token and self.test_service and self.test_service.running:
                self.test_service.cancel()
                return
            title = self._task_title or "任务"
            self.end_task(self._task_token,
                          message=f"任务超时：{title}（已 {int(elapsed)} 秒），状态已清除，可重试或在设置中调大超时",
                          failed=True)

    # ---- 兼容旧调用（安装/备份等页面仍用 show_busy / hide_busy）----
    def show_busy(self, message: str) -> None:
        if self._task_active:
            self.update_task(self._task_token, label=message)
            return
        self._legacy_token = self.begin_task(message or "正在处理…")

    def hide_busy(self) -> None:
        token = self._legacy_token or self._task_token
        self._legacy_token = 0
        self.end_task(token)

    def _status(self, message: str) -> None:
        if self._task_active:
            # 任务进行中，临时提示会覆盖任务文字，先存起来，任务结束后再显示
            self._pending_status = message
            return
        self.statusBar().showMessage(message, 8000)

    def closeEvent(self, event) -> None:  # noqa: N802
        from PySide6.QtCore import QThread
        jobs = [v for obj in [self, *self.pages] for v in vars(obj).values() if isinstance(v, QThread)]
        if self.ctx.scans or any(job.isRunning() for job in jobs):
            event.ignore()
            QMessageBox.information(self, "任务未完成", "扫描或文件操作仍在进行，请待任务结束后再退出。")
            return
        if self.test_service and self.test_service.running:
            if QMessageBox.question(self, "测试进行中",
                                    "仍有测试任务在运行，退出会终止调度。确定退出吗？") != QMessageBox.Yes:
                event.ignore()
                return
            self.test_service.cancel()
        self.session_watcher.check_now()
        if self.session_watcher._sessions and QMessageBox.question(
                self, "Blender 仍在运行", "现在退出管家将停止监测，本次关闭 Blender 后不会自动保存快照。确认退出管家吗？") != QMessageBox.Yes:
            event.ignore()
            return
        if self.session_watcher.busy():
            # 自动快照通常在 2-3 秒内完成；退出前等它写完，避免留下半个快照
            self.statusBar().showMessage("正在保存最后的偏好设置快照，请稍候…", 15000)
            QApplication.processEvents()
            if not self.session_watcher.wait_idle(12000):
                event.ignore()
                QMessageBox.information(self, "设置快照仍在保存", "请待偏好设置快照保存完成后再退出。")
                return
        if self._tray:
            self._tray.hide()
        addons_page = self.pages[2]
        if not addons_page.wait_background(6000):
            QMessageBox.information(
                self, "仍在计算",
                "插件扫描或版本标识仍在计算，请稍等片刻再退出。")
            event.ignore()
            return
        compat_page = self.pages[4]
        waiter = getattr(compat_page, "wait_background", None)
        if waiter and not waiter(6000):
            QMessageBox.information(
                self, "仍在计算", "多版本检测仍在计算，请稍等片刻再退出。")
            event.ignore()
            return
        settings_page = self.pages[6]
        waiter = getattr(settings_page, "wait_background", None)
        if waiter:
            waiter(3000)
        # 退出前停掉壁纸视频，避免 QMediaPlayer 析构时崩溃
        if self.wallpaper is not None:
            self.wallpaper.clear()
        event.accept()
