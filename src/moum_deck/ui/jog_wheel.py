"""Jog wheel, v4 `jog()` (README "Jog"): progress ring (ink, or DDJ blue when the track is
ending) over a well-coloured track, tile gap, hot-cue dots on the ring, black platter with
a ground ring + round "album art" + ink spindle, and a paper registration line. The
platter angle follows the playhead at 33.3 rpm x tempo, so it spins while playing and
stays put while stopped. Mouse drag = scratch / pitch-bend (F-00)."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen, QPixmap, QRegion, QTransform
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import theme

RPM = 33.3
ART_STEP = 4   # degrees between the pre-rotated album-art frames
ART_RATIO = 0.64        # album-art disc diameter / platter diameter (was 0.32; DEC-82)
GROUND_RATIO = 0.70     # the ground ring behind the art, same measure
LINE_LEN = 0.10         # registration line length / platter diameter (sits outside the art)
SPINDLE_R = 0.03 / ART_RATIO   # spindle dot radius as a fraction of the art disc diameter


class JogWheel(QWidget):
    touched = Signal(bool)
    rotated = Signal(float)  # signed delta, roughly in "fraction of a turn"

    def __init__(self, accent_color: str = theme.S2, parent=None, max_size: int = 200):
        super().__init__(parent)
        self.setMinimumSize(60, 60)
        # opaque: paints its own tile-coloured background, so Qt skips repainting every
        # ancestor's background underneath on each frame (a third of the per-frame cost)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.max_size = max_size
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        self.accent_color = accent_color
        self.art_color = theme.ART_COLORS[1]
        self.art_path: str | None = None
        self.progress_fraction = 0.0
        self.position_sec = 0.0
        self.tempo_factor = 1.0
        self.playing = False
        self.warning = False
        self.cue_fractions: list[tuple[float, str]] = []
        self._dragging = False
        self._last_angle = 0.0
        self._bg = QColor(theme.TILE)
        self._static_key = None
        self._art_key = None
        self._art_frames: dict[int, QPixmap] = {}
        self._sched_angle = -1.0     # angle of the last scheduled repaint (-1: repaint everything next)
        self._sched_region = QRegion()
        self._static_pm: QPixmap | None = None

    def theme_changed(self):
        """Palette switched: the static layer and the pre-rotated art frames carry colours."""
        self._bg = QColor(theme.TILE)
        self._static_key = None
        self._static_pm = None
        self._art_key = None
        self._art_frames = {}
        self._sched_angle = -1.0
        self.update()

    def hasHeightForWidth(self):  # noqa: N802
        return False

    def sizeHint(self):  # noqa: N802
        from PySide6.QtCore import QSize
        return QSize(self.max_size, self.max_size)

    def set_art_path(self, path: str | None):
        """Album cover shown in the centre of the platter (rotates with it)."""
        from .artwork_cache import artwork_cache

        self.art_path = str(path) if path else None
        if not getattr(self, "_art_hooked", False):
            artwork_cache().ready.connect(lambda p: self.update() if p == self.art_path else None)
            self._art_hooked = True
        self.update()

    def _angle_for(self, position_sec: float) -> float:
        return (position_sec * RPM * self.tempo_factor / 60.0 * 360.0) % 360.0

    def _angle(self) -> float:
        return self._angle_for(self.position_sec)

    def set_state(self, progress_fraction: float, playing: bool, warning: bool,
                  cue_fractions: list[tuple[float, str]], position_sec: float = 0.0, tempo_factor: float = 1.0):
        """Called ~60x a second per deck. Repaints only what changed: the whole wheel when the
        progress ring steps / the cues / the warning colour change, otherwise just the small
        area the turning art disc and registration line sweep through."""
        progress_fraction = max(0.0, min(1.0, progress_fraction))
        ring_changed = (round(progress_fraction * 720.0) != round(self.progress_fraction * 720.0)
                        or warning != self.warning or cue_fractions != self.cue_fractions)
        turned = position_sec != self.position_sec or tempo_factor != self.tempo_factor
        self.progress_fraction, self.playing, self.warning, self.cue_fractions = (
            progress_fraction, playing, warning, cue_fractions)
        self.position_sec, self.tempo_factor = position_sec, tempo_factor
        if ring_changed:
            self.update()
            self._remember_platter()
        elif turned:
            angle = self._angle()
            if self._sched_angle < 0:       # geometry changed / first call: repaint everything once
                self.update()
                self._remember_platter()
            elif abs(angle - self._sched_angle) >= 0.05:
                region = self._platter_region(angle)
                self.update(self._sched_region.united(region))     # where the line was + where it is now
                self._sched_angle, self._sched_region = angle, region

    def _remember_platter(self):
        angle = self._angle()
        self._sched_angle, self._sched_region = angle, self._platter_region(angle)

    def resizeEvent(self, event):  # noqa: N802
        self._sched_angle = -1.0
        super().resizeEvent(event)

    def _platter_region(self, angle: float) -> QRegion:
        """Pixels the registration line (at `angle`) and the art disc cover."""
        side, x0, y0 = self._geometry()
        cx, cy = x0 + side / 2, y0 + side / 2
        pr = side / 2 - side * 0.075
        d = pr * 2
        lw = max(2.0, side * 0.02)
        tr = QTransform()
        tr.rotate(angle)
        line = tr.mapRect(QRectF(-lw / 2, -pr + d * 0.04, lw, d * LINE_LEN)).translated(cx, cy)
        art = QRectF(cx - d * ART_RATIO / 2, cy - d * ART_RATIO / 2, d * ART_RATIO, d * ART_RATIO)
        region = QRegion(line.adjusted(-2, -2, 2, 2).toAlignedRect())
        return region.united(QRegion(art.adjusted(-2, -2, 2, 2).toAlignedRect()))

    # ---- painting -----------------------------------------------------
    # Only the art disc + registration line turn; the ring, tile gap, platter, ground
    # ring and spindle never move. Those static layers are drawn once into a pixmap (redrawn
    # only when the progress ring advances by a visible step, a cue changes, ...), so a frame
    # is one blit plus a small rotated art disc instead of ~10 anti-aliased shape fills.
    def _geometry(self):
        side = min(self.width(), self.height(), self.max_size)
        x0, y0 = int((self.width() - side) / 2), int((self.height() - side) / 2)
        return side, x0, y0

    def _art_pixmap(self, art_r: float):
        if not self.art_path:
            return None
        from .artwork_cache import artwork_cache

        return artwork_cache().pixmap(self.art_path, max(8, int(art_r * 2)), circle=True,
                                      dpr=self.devicePixelRatioF())

    def _static_layer(self, side: int, dpr: float, has_art: bool) -> QPixmap:
        span_q = int(round(self.progress_fraction * 720.0))   # 0.5 degree steps (< 1 px at 200 px)
        key = (side, dpr, span_q, self.warning, tuple(self.cue_fractions), self.art_color, has_art)
        if self._static_key == key and self._static_pm is not None:
            return self._static_pm
        pm = QPixmap(max(1, round(side * dpr)), max(1, round(side * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        outer = QRectF(0, 0, side, side)
        cx = cy = side / 2
        # 1. progress ring
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.WELL))
        p.drawEllipse(outer)
        span = span_q / 2.0
        if span > 0.1:
            p.setBrush(QColor(theme.WARNING if self.warning else theme.INK))
            p.drawPie(outer, 90 * 16, int(-span * 16))
        # 2. tile gap
        p.setBrush(QColor(theme.TILE))
        g = side * 0.046
        p.drawEllipse(outer.adjusted(g, g, -g, -g))
        # 3. hot cue dots on the ring
        dot = side * 0.034
        for frac, color in self.cue_fractions:
            a = math.radians(frac * 360.0 - 90)
            r = side / 2 - side * 0.006 - dot / 2
            px, py = cx + r * math.cos(a), cy + r * math.sin(a)
            p.setPen(QPen(QColor(theme.TILE), 1.5))
            p.setBrush(QColor(theme.cue_color(color)))
            p.drawEllipse(QPointF(px, py), dot / 2 + 0.75, dot / 2 + 0.75)
        p.setPen(Qt.NoPen)
        # 4. black platter, 5. ground ring (+ a flat art disc while there is no cover)
        pr = side / 2 - side * 0.075
        d = pr * 2
        p.setBrush(QColor(theme.PLATTER))
        p.drawEllipse(QPointF(cx, cy), pr, pr)
        p.setBrush(QColor(theme.GROUND))
        p.drawEllipse(QPointF(cx, cy), d * GROUND_RATIO / 2, d * GROUND_RATIO / 2)
        if not has_art:
            p.setBrush(QColor(self.art_color))
            p.drawEllipse(QPointF(cx, cy), d * ART_RATIO / 2, d * ART_RATIO / 2)
        p.end()
        self._static_key, self._static_pm = key, pm
        return pm

    def _art_frame(self, art_pm: QPixmap, art_r: float, dpr: float, angle: float) -> QPixmap:
        """Album art disc (with the spindle dot on it) pre-rotated to the nearest ART_STEP
        degrees, built on first use and kept: a turning platter then costs a plain blit per
        frame instead of an anti-aliased rotated pixmap draw (the most expensive step)."""
        n = max(8, round(2 * art_r * dpr))
        key = (self.art_path, n, dpr)
        if key != self._art_key:
            self._art_key, self._art_frames = key, {}
        step = int(round(angle / ART_STEP)) % (360 // ART_STEP)
        frame = self._art_frames.get(step)
        if frame is None:
            frame = QPixmap(n, n)
            frame.fill(Qt.transparent)
            q = QPainter(frame)
            q.setRenderHint(QPainter.Antialiasing)
            q.translate(n / 2, n / 2)
            q.rotate(step * ART_STEP)
            q.drawPixmap(QRectF(-n / 2, -n / 2, n, n), art_pm, QRectF(art_pm.rect()))
            q.rotate(-step * ART_STEP)
            q.setPen(Qt.NoPen)
            q.setBrush(QColor(theme.PLATTER))
            q.drawEllipse(QPointF(0, 0), n * SPINDLE_R, n * SPINDLE_R)   # spindle: d*0.03 radius on the art disc
            q.end()
            frame.setDevicePixelRatio(dpr)
            self._art_frames[step] = frame
        return frame

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), self._bg)
        p.setRenderHint(QPainter.Antialiasing)
        side, x0, y0 = self._geometry()
        dpr = self.devicePixelRatioF()
        cx, cy = x0 + side / 2, y0 + side / 2
        pr = side / 2 - side * 0.075
        d = pr * 2
        art_r = d * ART_RATIO / 2
        pm = self._art_pixmap(art_r)
        p.drawPixmap(x0, y0, self._static_layer(side, dpr, pm is not None))
        angle = self._angle()
        if pm is not None:
            frame = self._art_frame(pm, art_r, dpr, angle)
            half = frame.width() / dpr / 2
            p.drawPixmap(QPointF(round(cx * dpr - half * dpr) / dpr, round(cy * dpr - half * dpr) / dpr), frame)
        p.save()
        p.translate(cx, cy)
        p.rotate(angle)
        p.setPen(Qt.NoPen)
        if pm is None:
            p.setBrush(QColor(theme.PLATTER))
            p.drawEllipse(QPointF(0, 0), d * 0.03, d * 0.03)   # spindle (on the art frame otherwise)
        # 6. registration line
        lw = max(2.0, side * 0.02)
        p.setBrush(QColor(theme.PLATTER_MARK))
        p.drawRoundedRect(QRectF(-lw / 2, -pr + d * 0.04, lw, d * LINE_LEN), lw / 2, lw / 2)
        p.restore()
        p.end()

    def _angle_at(self, pos: QPointF) -> float:
        dx = pos.x() - self.width() / 2
        dy = pos.y() - self.height() / 2
        return math.degrees(math.atan2(dy, dx))

    def mousePressEvent(self, event: QMouseEvent):  # noqa: N802
        self._dragging = True
        self._last_angle = self._angle_at(event.position())
        self.touched.emit(True)

    def mouseMoveEvent(self, event: QMouseEvent):  # noqa: N802
        if not self._dragging:
            return
        angle = self._angle_at(event.position())
        delta = angle - self._last_angle
        if delta > 180:
            delta -= 360
        elif delta < -180:
            delta += 360
        self._last_angle = angle
        self.rotated.emit(delta / 360.0)

    def mouseReleaseEvent(self, event: QMouseEvent):  # noqa: N802
        self._dragging = False
        self.touched.emit(False)
