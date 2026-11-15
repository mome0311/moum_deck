"""Start-up splash window (the small window DCC tools show while they load).

Same look as moum player's splash: a frameless, transparent window; the app cuts the panel
image to rounded corners (PANEL_RADIUS) and draws the drop shadow (SHADOW_SPEC) in a margin
of SHADOW_MARGIN px around the panel. Window size = panel + 2 * margin.

Artwork is swappable without touching code - drop files into `ui/splash/`:

    splash.png      the panel image (square corners), shown at its own size (logical pixels)
    splash@2x.png   optional double-resolution version for HiDPI screens (same layout)
    splash.json     optional settings for the text drawn over the image (see below)

With no `splash.png` a placeholder is drawn: "moum deck" on the dark ink ground. The live
part (progress bar, percentage, status text, library/DB line, version) is drawn by this
class over either one; its coordinates are relative to the panel's top-left corner (inside
the margin). See `ui/splash/README.txt` for the artwork spec.

splash.json (every key optional; defaults = the splash_v02 design, see DEFAULTS below):
    show_version / show_status / show_progress / show_db   switch a part off
    text_color, status_color, muted_color                  text colours
    bar_rect [x, y, w, h], bar_radius, bar_bg, bar_fill    progress bar
    status_pos, percent_pos, db_text_pos, version_pos      [x, baseline y] (right edge for
                                                           percent_pos / version_pos)
    db_dot [cx, cy, r], db_colors {state: colour}          DB line dot
    font_size, small_font_size, live_opacity
    min_seconds                keep the splash up at least this long (from when it appears)
    linger_seconds             ... and this long after loading has finished
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QApplication, QSplashScreen

from .. import __version__
from . import theme
from .shadow import paint_shadow

logger = logging.getLogger(__name__)

SPLASH_DIR = Path(__file__).parent / "splash"
PLACEHOLDER_SIZE = (560, 340)          # logical pixels (same as the design); artwork may use any size
PANEL_RADIUS = 24                      # corner radius of the panel (logical px)
SHADOW_MARGIN = 56                     # transparent margin around the panel, for the shadow (logical px)
SHADOW_SPEC = (30, 80, (60, 50, 40, 0.22))   # CSS box-shadow: 0 30px 80px rgba(60,50,40,.22)
SMALL_WEIGHT = 700                     # DB line + version
SMALL_SPACING_EM = 0.06                # their letter spacing
BIG_WEIGHT = 600                       # status + percentage
# DB line: state -> (default dot colour, text)
LIBRARY_STATES = {
    "connecting": ("#57514b", "MOUM PLAYER DB · CONNECTING"),
    "connected": ("#3cc4b8", "MOUM PLAYER DB · CONNECTED"),
    "offline": ("#ff6b5e", "MOUM PLAYER DB · OFFLINE"),
}
# Defaults are the splash_v02 design (560x340 logical px). Positions are in image pixels;
# text positions are the baseline (x = left edge, or right edge for the right-aligned ones).
DEFAULTS = {
    "show_version": True,
    "show_status": True,
    "show_progress": True,             # the bar and the percentage
    "show_db": True,                   # the library dot + line
    "text_color": "#f1ede8",           # status text
    "status_color": None,              # None: text_color
    "muted_color": "#ada59c",          # percentage, DB line, version
    "bar_rect": [40, 241, 480, 5],     # x, y, width, height
    "bar_radius": 2.5,
    "bar_bg": "#3b3733",
    "bar_fill": "#f1ede8",
    "status_pos": [40, 270],           # left edge, baseline
    "percent_pos": [520, 270],         # right edge, baseline
    "db_dot": [43.5, 303, 3.5],        # centre x, centre y, radius
    "db_colors": {                     # per library state; missing states use the built-in colour
        "connecting": "#57514b",
        "connected": "#3cc4b8",
        "offline": "#ff6b5e",
    },
    "db_text_pos": [55, 307],          # left edge, baseline
    "version_pos": [520, 307],         # right edge, baseline
    "font_size": 13,                   # status + percentage
    "small_font_size": 11,             # DB line + version
    "live_opacity": 0.9,
    "min_seconds": 3.0,
    "linger_seconds": 1.5,
}


_COLOR_KEYS = ("text_color", "status_color", "muted_color", "bar_bg", "bar_fill")


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_color(v) -> bool:
    return isinstance(v, str) and QColor.isValidColorName(v)


def _valid(key: str, value) -> bool:
    """Does `value` have the same shape as the default of `key`?"""
    default = DEFAULTS[key]
    if key in _COLOR_KEYS:
        return _is_color(value) or (value is None and default is None)
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, dict):
        return isinstance(value, dict) and all(isinstance(k, str) and _is_color(v) for k, v in value.items())
    if isinstance(default, list):
        return isinstance(value, list) and len(value) == len(default) and all(_is_number(v) for v in value)
    if _is_number(default):
        return _is_number(value)
    return False


def load_config(folder: Path = SPLASH_DIR) -> dict:
    cfg = dict(DEFAULTS)
    path = folder / "splash.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key, value in data.items():
                    if key not in DEFAULTS:
                        continue
                    if _valid(key, value):
                        cfg[key] = value
                    else:
                        logger.warning("splash.json: ignoring %r (wrong type), using the default", key)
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
        super().__init__()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)    # rounded corners + shadow are drawn here
        self._panel = art if art is not None else placeholder(dpr)
        d = self._panel.devicePixelRatio() or 1.0
        self.panel_size = (int(round(self._panel.width() / d)), int(round(self._panel.height() / d)))
        self.setFixedSize(self.panel_size[0] + 2 * SHADOW_MARGIN, self.panel_size[1] + 2 * SHADOW_MARGIN)
        if screen is not None:
            g = screen.availableGeometry()
            self.move(g.center().x() - self.width() // 2, g.center().y() - self.height() // 2)
        self._status = ""
        self._progress = 0.0
        self._library_state = "connecting"
        self._shown_at = time.monotonic()

    @staticmethod
    def version_text() -> str:
        """The app version as drawn on the splash: "v2.1.1"."""
        return f"v{__version__}"

    def percent_text(self) -> str:
        return f"{int(round(self._progress * 100))}%"

    def _font(self, key: str, weight: int, spacing_em: float = 0.0, tnum: bool = False) -> QFont:
        font = QFont(theme.FONT_FAMILY)
        size = max(1, int(self.config[key]))
        font.setPixelSize(size)
        font.setWeight(QFont.Weight(weight))
        font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        if spacing_em:
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing_em * size)
        if tnum:
            try:
                font.setFeature(QFont.Tag("tnum"), 1)        # tabular (fixed-width) digits
            except (AttributeError, TypeError):              # Qt < 6.7: no OpenType feature API
                pass
        return font

    def _text(self, painter: QPainter, font: QFont, color: str, x: float, y: float, text: str,
              right: bool = False):
        """Draw `text` with its baseline at y; x is the left edge (or the right edge if `right`)."""
        painter.setFont(font)
        painter.setPen(QColor(color))
        if right:
            x -= QFontMetricsF(font).horizontalAdvance(text)
        painter.drawText(QPointF(x, y), text)

    def paintEvent(self, event):  # noqa: N802 - Qt override
        """Shadow, the panel image cut to rounded corners, then the live part on top."""
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            pw, ph = self.panel_size
            rect = QRectF(SHADOW_MARGIN, SHADOW_MARGIN, pw, ph)
            paint_shadow(p, rect, PANEL_RADIUS, SHADOW_SPEC)
            clip = QPainterPath()
            clip.addRoundedRect(rect, PANEL_RADIUS, PANEL_RADIUS)
            p.save()
            p.setClipPath(clip)
            p.drawPixmap(rect, self._panel, QRectF(self._panel.rect()))
            p.restore()
            p.save()
            p.translate(SHADOW_MARGIN, SHADOW_MARGIN)        # live coordinates: panel top-left
            self._draw_live(p)
            p.restore()
        finally:
            p.end()

    def _draw_live(self, painter: QPainter):
        cfg = self.config
        painter.setOpacity(float(cfg["live_opacity"]))
        text_color = str(cfg["text_color"])
        muted = str(cfg["muted_color"])
        big = self._font("font_size", BIG_WEIGHT)
        big_num = self._font("font_size", BIG_WEIGHT, tnum=True)
        small = self._font("small_font_size", SMALL_WEIGHT, SMALL_SPACING_EM)
        if cfg["show_progress"]:
            bx, by, bw, bh = (float(v) for v in cfg["bar_rect"])
            radius = float(cfg["bar_radius"])
            painter.setPen(Qt.NoPen)
            for color, width in ((cfg["bar_bg"], bw), (cfg["bar_fill"], bw * self._progress)):
                if width <= 0:
                    continue
                r = min(radius, width / 2, bh / 2)
                path = QPainterPath()
                path.addRoundedRect(QRectF(bx, by, width, bh), r, r)
                painter.fillPath(path, QColor(str(color)))
            px, py = cfg["percent_pos"]
            self._text(painter, big_num, muted, float(px), float(py), self.percent_text(), right=True)
        if cfg["show_status"] and self._status:
            sx, sy = cfg["status_pos"]
            self._text(painter, big, str(cfg["status_color"] or text_color), float(sx), float(sy), self._status)
        if cfg["show_db"]:
            dot_color, label = LIBRARY_STATES[self._library_state]
            cx, cy, radius = (float(v) for v in cfg["db_dot"])
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(str(cfg["db_colors"].get(self._library_state, dot_color))))
            painter.drawEllipse(QPointF(cx, cy), radius, radius)
            tx, ty = cfg["db_text_pos"]
            self._text(painter, small, muted, float(tx), float(ty), label)
        if cfg["show_version"]:
            vx, vy = cfg["version_pos"]
            self._text(painter, small, muted, float(vx), float(vy), self.version_text(), right=True)

    def set_status(self, text: str):
        """Show a start-up step ("Loading library...") and let the screen update now."""
        self._status = text
        self._refresh()

    def set_progress(self, fraction: float):
        """Fill the progress bar to `fraction` (0..1, clamped) and update the percentage."""
        try:
            value = float(fraction)
        except (TypeError, ValueError):
            return
        self._progress = min(1.0, max(0.0, value))
        self._refresh()

    def set_library_state(self, state: str):
        """DB line: "connecting" (grey dot), "connected" (teal) or "offline" (red: the shared
        library could not be opened and a temporary one is used)."""
        if state not in LIBRARY_STATES:
            raise ValueError(f"unknown library state: {state!r}")
        self._library_state = state
        self._refresh()

    def _refresh(self):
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
