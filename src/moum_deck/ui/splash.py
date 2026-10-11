"""Start-up splash window (the small window DCC tools show while they load).

Artwork is swappable without touching code - drop files into `ui/splash/`:

    splash.png      the splash image, shown at its own size (logical pixels)
    splash@2x.png   optional double-resolution version for HiDPI screens (same layout)
    splash.json     optional settings for the text drawn over the image (see below)

Transparent pixels stay transparent (rounded corners show the desktop behind them).
With no `splash.png` a placeholder is drawn: "moum deck", the version and the start-up
status line on the dark ink ground. See `ui/splash/README.txt` for the artwork spec.

splash.json (every key optional):
    {
      "show_version": true,            draw "Version x.y.z"
      "show_status": true,             draw the start-up status line ("Loading library...")
      "text_color": "#f2ece4",         colour of both lines
      "status_color": "#e7e7e7",       colour of the status line (default: text_color)
      "version_pos": [40, 360],        top-left of the version line, in image pixels
      "status_pos": [40, 384],         top-left of the status line, in image pixels
      "font_size": 12,                 pixel size of both lines
      "min_seconds": 3.0,              keep the splash up at least this long (from when it appears)
      "linger_seconds": 1.5            ... and this long after loading has finished
    }
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QSplashScreen

from .. import __version__
from . import theme

logger = logging.getLogger(__name__)

SPLASH_DIR = Path(__file__).parent / "splash"
PLACEHOLDER_SIZE = (720, 420)          # logical pixels; artwork may use any size
DEFAULTS = {
    "show_version": True,
    "show_status": True,
    "text_color": "#f2ece4",
    "status_color": None,              # None: text_color
    "version_pos": None,               # None: bottom-left, above the status line
    "status_pos": None,                # None: bottom-left
    "font_size": 12,
    "min_seconds": 3.0,
    "linger_seconds": 1.5,
}


def load_config(folder: Path = SPLASH_DIR) -> dict:
    cfg = dict(DEFAULTS)
    path = folder / "splash.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
        except (OSError, ValueError):
            logger.warning("ignoring unreadable %s", path)
    return cfg


def load_artwork(folder: Path = SPLASH_DIR, dpr: float = 1.0) -> QPixmap | None:
    """The user's splash image (the @2x file on HiDPI screens when present), or None."""
    base, hi = folder / "splash.png", folder / "splash@2x.png"
    if dpr > 1.0 and hi.exists():
        pm = QPixmap(str(hi))
        if not pm.isNull():
            pm.setDevicePixelRatio(2.0)
            return pm
    if base.exists():
        pm = QPixmap(str(base))
        if not pm.isNull():
            return pm
    return None


def placeholder(dpr: float = 1.0) -> QPixmap:
    """Temporary artwork until the real one exists: name + identity dots on the ink ground."""
    w, h = PLACEHOLDER_SIZE
    pm = QPixmap(int(w * dpr), int(h * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(QColor("#171513"))
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    from .app_icon import app_icon
    icon = app_icon()
    if not icon.isNull():
        icon.paint(p, 38, 30, 44, 44)               # the app icon above the name
    else:
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.S2))
        p.drawEllipse(QRectF(40, 44, 14, 14))
        p.setBrush(QColor(theme.DDJ))
        p.drawEllipse(QRectF(60, 44, 14, 14))
    title = QFont(theme.FONT_FAMILY)
    title.setPixelSize(64)
    title.setWeight(QFont.Weight.ExtraBold)
    title.setLetterSpacing(QFont.PercentageSpacing, 97)
    p.setFont(title)
    p.setPen(QColor("#f2ece4"))
    p.drawText(QRectF(36, 84, w - 72, 90), Qt.AlignLeft | Qt.AlignTop, "moum deck")
    sub = QFont(theme.FONT_FAMILY)
    sub.setPixelSize(18)
    sub.setWeight(QFont.Weight.DemiBold)
    p.setFont(sub)
    p.setPen(QColor("#8f857a"))
    p.drawText(QRectF(40, 162, w - 80, 30), Qt.AlignLeft | Qt.AlignTop, "DJ software")
    p.end()
    return pm


class Splash(QSplashScreen):
    """QSplashScreen that draws the version and a status line over the artwork."""

    def __init__(self, folder: Path = SPLASH_DIR):
        screen = QGuiApplication.primaryScreen()
        dpr = screen.devicePixelRatio() if screen is not None else 1.0
        self.config = load_config(folder)
        art = load_artwork(folder, dpr)
        self.uses_artwork = art is not None
        super().__init__(art if art is not None else placeholder(dpr))
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        if art is not None and art.hasAlphaChannel():
            # rounded corners / cut-outs: show the desktop there, not a black box
            self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._status = ""
        self._shown_at = time.monotonic()

    def _lines_geometry(self) -> tuple[tuple[float, float], tuple[float, float]]:
        pm = self.pixmap()
        h = pm.height() / pm.devicePixelRatio()
        size = float(self.config["font_size"])
        status = self.config["status_pos"] or (40.0, h - 40.0 - size)
        version = self.config["version_pos"] or (40.0, status[1] - size * 1.9)
        return (float(version[0]), float(version[1])), (float(status[0]), float(status[1]))

    def drawContents(self, painter: QPainter):  # noqa: N802 - Qt override
        painter.setRenderHint(QPainter.TextAntialiasing)
        font = QFont(theme.FONT_FAMILY)
        font.setPixelSize(int(self.config["font_size"]))
        font.setWeight(QFont.Weight.Medium)
        painter.setFont(font)
        painter.setPen(QColor(str(self.config["text_color"])))
        (vx, vy), (sx, sy) = self._lines_geometry()
        width = self.width() - sx - 20
        if self.config["show_version"]:
            painter.drawText(QRectF(vx, vy, width, 24), Qt.AlignLeft | Qt.AlignTop, f"Version {__version__}")
        if self.config["show_status"] and self._status:
            painter.setPen(QColor(str(self.config["status_color"] or self.config["text_color"])))
            painter.drawText(QRectF(sx, sy, width, 24), Qt.AlignLeft | Qt.AlignTop, self._status)

    def set_status(self, text: str):
        """Show a start-up step ("Loading library...") and let the screen update now."""
        self._status = text
        self.repaint()
        QApplication.processEvents()

    def finish_after_min_time(self, window):
        """Close once `window` is up: `linger_seconds` after loading finished (now), and not
        before `min_seconds` since the splash appeared (no flash on fast PCs)."""
        try:
            linger = max(0.0, float(self.config.get("linger_seconds") or 0.0))
            minimum = float(self.config["min_seconds"])
        except (TypeError, ValueError):
            linger, minimum = 0.0, 0.0
        remaining = max(minimum - (time.monotonic() - self._shown_at), linger)
        if remaining > 0:
            end = time.monotonic() + remaining
            while time.monotonic() < end:
                QApplication.processEvents()
                time.sleep(0.01)
        self.finish(window)
