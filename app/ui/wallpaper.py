"""动态壁纸与软件图标。

完全离线、零外部依赖：视频走 Qt 自带的 QtMultimedia（QMediaPlayer +
QVideoSink），每一帧转成 QPixmap 交给主窗口背景绘制；动图用 QMovie，
静态图直接 QPixmap。不使用 QVideoWidget，避免与无边框透明窗口合成冲突，
也方便在上面叠加暗化蒙版和环境光。
"""
from __future__ import annotations

from pathlib import Path
from time import monotonic

from PySide6.QtCore import QObject, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QMovie, QPainter, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink

# 按后缀自动识别素材类型；Qt 的媒体后端在 Windows 上已支持 mp4/webm/mov 等
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v", ".mkv", ".avi"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
GIF_EXTS = {".gif"}


def detect_kind(path: str) -> str:
    """返回 video / image / gif / 空串。"""
    if not path:
        return ""
    ext = Path(path).suffix.lower()
    if ext in GIF_EXTS:
        return "gif"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in IMAGE_EXTS:
        return "image"
    return ""


def make_app_icon(custom_path: str = "") -> QIcon:
    """生成软件图标：优先用用户指定的图片，其次用内置 .ico，最后画一个兜底图标。"""
    if custom_path:
        icon = QIcon(custom_path)
        if not icon.isNull():
            pix = icon.pixmap(64, 64)
            if not pix.isNull():
                return icon
    builtin = Path(__file__).with_name("blender.ico")
    if builtin.exists():
        icon = QIcon(str(builtin))
        if not icon.isNull():
            return icon
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor("#315b87"))
    painter.setPen(QColor("#82baff"))
    painter.drawRoundedRect(4, 4, 56, 56, 12, 12)
    painter.setPen(QColor("#e6f2ff"))
    painter.setFont(QFont("Microsoft YaHei UI", 26, QFont.Bold))
    painter.drawText(pixmap.rect(), Qt.AlignCenter, "B")
    painter.end()
    return QIcon(pixmap)


class WallpaperEngine(QObject):
    """管理一张壁纸：视频 / 动图 / 静态图片。

    用法：
        engine = WallpaperEngine(window)
        engine.frameChanged.connect(backdrop.update)   # 新帧到达时重绘背景
        engine.set_wallpaper(path)
        painter.drawPixmap(..., engine.current_pixmap())  # 在背景里绘制
    """

    frameChanged = Signal()

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._player: QMediaPlayer | None = None
        self._audio: QAudioOutput | None = None
        self._sink: QVideoSink | None = None
        self._movie: QMovie | None = None
        self._pixmap = QPixmap()
        self._kind = ""
        self._path = ""
        self._paused = False
        self._pause_reasons: set[str] = set()
        self._refresh_rate = 20
        self._muted = True
        self._volume = 50
        self._speed = 1.0
        self._last_video_frame = 0.0

    # ---------- 对外状态 ----------
    def kind(self) -> str:
        return self._kind

    def path(self) -> str:
        return self._path

    def is_active(self) -> bool:
        return self._kind != "" and not self._pixmap.isNull()

    def current_pixmap(self) -> QPixmap:
        return self._pixmap

    def apply_playback_settings(self, refresh_rate: int | None = None,
                                muted: bool | None = None,
                                volume: int | None = None,
                                speed: float | None = None) -> None:
        if refresh_rate is not None:
            self._refresh_rate = max(1, min(60, int(refresh_rate)))
        if muted is not None:
            self._muted = bool(muted)
        if volume is not None:
            self._volume = max(0, min(100, int(volume)))
        if speed is not None:
            self._speed = max(0.25, min(2.0, float(speed)))
        if self._audio is not None:
            self._audio.setMuted(self._muted)
            self._audio.setVolume(self._volume / 100.0)
        if self._player is not None:
            self._player.setPlaybackRate(self._speed)
        if self._movie is not None:
            self._movie.setSpeed(round(self._speed * 100))

    def thumbnail(self, size: QSize) -> QPixmap:
        """给卡片 / 对话框预览用的缩略图（按比例裁剪铺满）。"""
        if self._pixmap.isNull() or size.width() <= 0 or size.height() <= 0:
            return QPixmap()
        return self._pixmap.scaled(
            size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)

    # ---------- 设置 / 清除 ----------
    def set_wallpaper(self, path: str) -> bool:
        self.clear()
        path = str(path or "")
        if not path:
            return False
        file = Path(path)
        if not file.is_file():
            return False
        kind = detect_kind(path)
        if not kind:
            return False
        self._path = path
        self._kind = kind
        if kind == "image":
            pix = QPixmap(path)
            if pix.isNull():
                self.clear()
                return False
            self._pixmap = pix
            self.frameChanged.emit()
            return True
        if kind == "gif":
            self._movie = QMovie(path)
            if not self._movie.isValid():
                self.clear()
                return False
            self._movie.frameChanged.connect(self._on_movie_frame)
            self.apply_playback_settings()
            self._movie.start()
            self._apply_pause_state()
            return True
        # video
        self._sink = QVideoSink(self)
        self._sink.videoFrameChanged.connect(self._on_frame)
        self._player = QMediaPlayer(self)
        self._audio = QAudioOutput(self)
        self._player.setAudioOutput(self._audio)
        self._player.setVideoSink(self._sink)
        self._player.setLoops(QMediaPlayer.Loops.Infinite)
        self.apply_playback_settings()
        self._player.setSource(QUrl.fromLocalFile(path))
        if not self._pause_reasons:
            self._player.play()
        self._apply_pause_state()
        return True

    def clear(self) -> None:
        if self._player is not None:
            try:
                self._player.stop()
            except Exception:
                pass
            self._player.deleteLater()
            self._player = None
        self._sink = None
        if self._movie is not None:
            try:
                self._movie.stop()
            except Exception:
                pass
            self._movie.deleteLater()
            self._movie = None
        if self._audio is not None:
            self._audio.deleteLater()
            self._audio = None
        self._pixmap = QPixmap()
        self._kind = ""
        self._path = ""
        self._pause_reasons.clear()
        self._paused = False
        self._last_video_frame = 0.0
        self.frameChanged.emit()

    # ---------- 暂停 / 恢复 ----------
    def set_pause_reason(self, reason: str, paused: bool) -> None:
        if paused:
            self._pause_reasons.add(reason)
        else:
            self._pause_reasons.discard(reason)
        self._apply_pause_state()

    def pause(self) -> None:
        self.set_pause_reason("manual", True)

    def resume(self) -> None:
        self.set_pause_reason("manual", False)

    def _apply_pause_state(self) -> None:
        paused = bool(self._pause_reasons)
        if paused == self._paused:
            return
        self._paused = paused
        if self._player is not None:
            if paused:
                self._player.pause()
            elif self._player.source().isValid():
                self._player.play()
        if self._movie is not None:
            self._movie.setPaused(paused)
        if not paused:
            self._last_video_frame = 0.0

    def is_paused(self) -> bool:
        return self._paused

    def pause_reasons(self) -> frozenset[str]:
        return frozenset(self._pause_reasons)

    # ---------- 内部回调 ----------
    def _on_frame(self, frame) -> None:
        if self._paused or frame is None or not frame.isValid():
            return
        now = monotonic()
        if now - self._last_video_frame < 1 / self._refresh_rate:
            return
        try:
            image = frame.toImage()
            if image.isNull():
                return
            self._pixmap = QPixmap.fromImage(image)
        except Exception:
            return
        self._last_video_frame = now
        self.frameChanged.emit()

    def _on_movie_frame(self, _frame_number: int) -> None:
        if self._movie is None:
            return
        pix = self._movie.currentPixmap()
        if pix.isNull():
            return
        self._pixmap = pix
        self.frameChanged.emit()
