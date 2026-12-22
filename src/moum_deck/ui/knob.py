"""Rotary knob, v4 look: solid ink circle with a 3x9 ground-coloured pointer, rotated
(value - 0.5) x 270 degrees. Drag vertically (or scroll) to change the value; double-click
returns to the centre."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import theme


class Knob(QWidget):
    valueChanged = Signal(float)

    RING = 4.2        # px between the widget edge and the disc when a value ring is drawn

    def __init__(self, value: float = 0.5, size: int = 28, parent=None, ring_color: str | None = None):
        super().__init__(parent)
        self.ring_color = ring_color      # a hex colour: draw the value as an arc around the disc (from the centre)
        self._value = value
        self._default = value
        self.setFixedSize(size, size)
        self._drag_start_y = None
        self._drag_start_value = value
        self.setCursor(Qt.SizeVerCursor)

    def value(self) -> float:
        return self._value

    @property
    def dragging(self) -> bool:
        return self._drag_start_y is not None

    def sync_value(self, v: float):
        """Follow an external change (hardware knob) without emitting valueChanged."""
        if not self.dragging and abs(v - self._value) > 0.002:
            self.setValue(v)

    def setValue(self, v: float):  # noqa: N802 - Qt-style API to match other widgets
        v = max(0.0, min(1.0, v))
        if v != self._value:
            self._value = v
            self.update()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        full = min(self.width(), self.height())
        side = full
        if self.ring_color:
            side = max(8.0, full - 2 * self.RING)
            self._paint_ring(painter, full)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(theme.INK))
        painter.drawEllipse(QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side))
        painter.translate(self.width() / 2, self.height() / 2)
        painter.rotate((self._value - 0.5) * 270)
        # pointer: 3 x 9 at 28px, scaled with the knob
        pw, ph = max(2.0, side * 3 / 28), side * 9 / 28
        painter.setBrush(QColor(theme.GROUND))
        painter.drawRoundedRect(QRectF(-pw / 2, -side / 2 + side * 0.08, pw, ph), pw / 2, pw / 2)
        painter.end()

    def _paint_ring(self, painter: QPainter, full: float):
        """The sweep (-135..135 degrees, 12 o'clock = centre) as a faint track with the value
        arc on it, from the centre to the pointer."""
        inset = 1.6
        r = QRectF((self.width() - full) / 2 + inset, (self.height() - full) / 2 + inset, full - 2 * inset, full - 2 * inset)
        painter.setBrush(Qt.NoBrush)
        track = QColor(theme.GROOVE)
        track.setAlpha(230)
        pen = QPen(track, 1.6)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.drawArc(r, 225 * 16, -270 * 16)                  # Qt: 0 = 3 o'clock, counter-clockwise
        sweep = (self._value - 0.5) * 270                        # degrees clockwise from 12 o'clock
        painter.setPen(Qt.NoPen)                                 # the centre mark, in the band's colour
        painter.setBrush(QColor(self.ring_color))
        cx, cy = r.center().x(), r.top()
        painter.drawEllipse(QRectF(cx - 1.6, cy - 1.6, 3.2, 3.2))
        painter.setBrush(Qt.NoBrush)
        if abs(sweep) > 0.5:
            pen = QPen(QColor(self.ring_color), 2.2)
            pen.setCapStyle(Qt.RoundCap)
            painter.setPen(pen)
            painter.drawArc(r, 90 * 16, int(-sweep * 16))

    def mousePressEvent(self, event: QMouseEvent):  # noqa: N802
        self._drag_start_y = event.position().y()
        self._drag_start_value = self._value

    def mouseMoveEvent(self, event: QMouseEvent):  # noqa: N802
        if self._drag_start_y is None:
            return
        delta = self._drag_start_y - event.position().y()
        self.setValue(self._drag_start_value + delta / 150.0)
        self.valueChanged.emit(self._value)

    def mouseReleaseEvent(self, event: QMouseEvent):  # noqa: N802
        self._drag_start_y = None

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        self.setValue(self._default)
        self.valueChanged.emit(self._value)

    def wheelEvent(self, event):  # noqa: N802
        step = 0.02 if event.angleDelta().y() > 0 else -0.02
        self.setValue(self._value + step)
        self.valueChanged.emit(self._value)
