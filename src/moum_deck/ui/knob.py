"""Rotary knob, v4 look: solid ink circle with a 3x9 ground-coloured pointer, rotated
(value - 0.5) x 270 degrees. Drag vertically (or scroll) to change the value; double-click
returns to the centre."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter
from PySide6.QtWidgets import QWidget

from . import theme


class Knob(QWidget):
    valueChanged = Signal(float)

    def __init__(self, value: float = 0.5, size: int = 28, parent=None):
        super().__init__(parent)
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
        side = min(self.width(), self.height())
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
