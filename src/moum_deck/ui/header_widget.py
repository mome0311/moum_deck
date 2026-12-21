"""Main-screen header, v4 (`HeaderV4.dc.html`, 1920x104, padding 0 32px, gap 40px):
the app icon (DEC-99: replaces the "moum deck / 2 decks" title), two controller status blocks, 2 / 4 Decks segment (+ Columns / Rows
switch), MASTER OUT, BUFFER, clock, and the dotted Settings pill."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRect, Qt, Signal
from PySide6.QtGui import QPainter, QPainterPath, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from . import theme
from .i18n import tip, tr
from .widgets import Dot, Pill, Segment, label, set_label_color, small_label


class GearPill(Pill):
    """A round dotted button with a gear on it: the Settings menu."""

    TEETH = 8

    def __init__(self, height: int = 44, parent=None):
        super().__init__("", height=height, px=14, variant="dotted", pad=height // 2, parent=parent)
        self.setFixedWidth(height)

    @classmethod
    def _gear(cls) -> QPainterPath:
        """Eight square teeth round a body with a hole, drawn on a grid centred on (0, 0)."""
        outer, inner, hole = 10.4, 7.6, 3.3
        body = QPainterPath()
        pts = []
        for i in range(cls.TEETH):
            for k, radius in enumerate((inner, outer, outer, inner)):     # root, tooth flank, tooth top, flank
                angle = math.radians((i + (k - 1.5) * 0.19) * 360.0 / cls.TEETH)
                pts.append(QPointF(radius * math.cos(angle), radius * math.sin(angle)))
        body.addPolygon(QPolygonF(pts))
        body.closeSubpath()
        holes = QPainterPath()
        holes.addEllipse(QPointF(0, 0), hole, hole)
        return body.subtracted(holes)

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)                       # the pill itself (dotted border, hover fill)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        k = self.height() / 44.0 * 1.0
        p.translate(self.width() / 2, self.height() / 2)
        p.scale(k, k)
        p.setPen(Qt.NoPen)
        p.setBrush(self._colors()[1])
        p.drawPath(self._gear())
        p.end()


class AppMark(QWidget):
    """The moum deck icon at the left of the header (sharp at any scale: drawn from the
    multi-size icon each paint)."""

    def __init__(self, size: int = 60, parent=None):
        super().__init__(parent)
        from .app_icon import app_icon
        self._icon = app_icon()
        self.set_size(size)
        self.setToolTip("moum deck")

    def set_size(self, size: int):
        self.mark_size = size
        self.setFixedSize(size, size)
        self.update()

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        self._icon.paint(p, QRect(0, 0, self.width(), self.height()))
        p.end()


class ControllerStatus(QWidget):
    def __init__(self):
        super().__init__()
        self.dot = Dot(theme.GROOVE, 12)
        self.name = label("—", 15, 700)
        self.sub = label(tr("Not connected"), 12, 500, theme.MUTE)
        col = QVBoxLayout()
        col.setSpacing(1)
        col.setContentsMargins(0, 0, 0, 0)
        col.addWidget(self.name)
        col.addWidget(self.sub)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addWidget(self.dot, 0, Qt.AlignVCenter)
        lay.addLayout(col)
        self.setFixedHeight(40)

    def set_state(self, name: str, sub: str, color: str):
        self.name.setText(name)
        self.sub.setText(sub)
        self.dot.set_color(color)


class HeaderWidget(QWidget):
    deck_count_changed = Signal(int)
    layout_changed = Signal(str)
    settings_clicked = Signal()
    record_clicked = Signal()
    update_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(104)
        self.title = AppMark(60)
        self.controller_status = {"slot1": ControllerStatus(), "slot2": ControllerStatus()}
        self.deck_segment = Segment([("2", tr("2 Decks")), ("4", tr("4 Decks"))], current="2", groove=theme.TILE,
                                    item_height=32, px=14, pad=4, item_pad=18)
        self.deck_segment.changed.connect(lambda k: self.deck_count_changed.emit(int(k)))
        self.layout_segment = Segment([("columns", tr("Columns")), ("rows", tr("Rows"))], current="columns",
                                      groove=theme.TILE, item_height=32, px=14, pad=4, item_pad=16)
        self.layout_segment.changed.connect(self.layout_changed)
        self.master_out_value = label("-", 15, 700)
        self.buffer_value = label("-", 15, 700)
        self.clock_label = label("--:--", 30, 800)
        self.record_button = Pill(tr("● Rec"), height=44, px=14, variant="dotted", pad=18)
        self.record_button.clicked.connect(self.record_clicked)
        self.update_button = Pill(tr("Update available"), height=44, px=14, variant="secondary", pad=20)
        self.update_button.dot_color = theme.S2
        self.update_button.clicked.connect(self.update_clicked)
        self.update_button.setVisible(False)
        self.partner_chip = label("", 12, 700)            # the partner's name on a short screen (no band there)
        self.partner_chip.setVisible(False)
        self.partner_dot = Dot(theme.SOFT, 12)            # Partner PC: grey = looking, green = connected
        self.partner_dot.setVisible(False)
        self.settings_button = GearPill(44)               # the Settings menu (the gear replaces the "Settings" pill)
        tip(self.settings_button, tr("Settings"))
        self.settings_button.clicked.connect(self.settings_clicked)

        def stat(caption: str, value) -> QWidget:
            box = QWidget()
            col = QVBoxLayout(box)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(2)
            col.addWidget(small_label(caption))
            col.addWidget(value)
            box.setFixedHeight(40)
            return box

        lay = QHBoxLayout(self)
        lay.setContentsMargins(32, 0, 32, 0)
        lay.setSpacing(40)
        lay.addWidget(self.title)
        ctrl = QHBoxLayout()
        ctrl.setSpacing(28)
        ctrl.addWidget(self.controller_status["slot1"])
        ctrl.addWidget(self.controller_status["slot2"])
        lay.addLayout(ctrl)
        lay.addSpacing(12)
        lay.addWidget(self.partner_chip)
        lay.addStretch(1)
        seg = QHBoxLayout()
        seg.setSpacing(10)
        seg.addWidget(self.deck_segment)
        seg.addWidget(self.layout_segment)
        lay.addLayout(seg)
        self.master_stat = stat(tr("MASTER OUT"), self.master_out_value)
        self.buffer_stat = stat(tr("BUFFER"), self.buffer_value)
        lay.addWidget(self.master_stat)
        lay.addWidget(self.buffer_stat)
        lay.addWidget(self.clock_label)
        right = QHBoxLayout()
        right.setSpacing(10)
        right.addWidget(self.update_button)
        right.addWidget(self.record_button)
        right.addWidget(self.partner_dot)
        right.addWidget(self.settings_button)
        lay.addLayout(right)
        self._layout = lay
        # below the design width (1920) the header drops its least important parts
        # instead of forcing the window wider than the screen (see resizeEvent)
        self.setMinimumWidth(760)
        self._density = None

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        w = self.width()
        state = (w < 1780, w < 1560, w < 1300, w < 1080)
        if state == self._density:
            return
        self._density = state
        roomy, medium, narrow, tiny = (not state[0]), state[1], state[2], state[3]
        self._layout.setSpacing(40 if roomy else 20)
        self.layout_segment.setVisible(not medium)    # also in Workspace menu / Settings
        self.buffer_stat.setVisible(not narrow)
        self.master_stat.setVisible(not narrow)
        self.controller_status["slot2"].setVisible(not tiny)
        self.title.set_size(60 if roomy else 52)

    def set_mode(self, deck_count: int, layout: str):
        self.deck_segment.set_current(str(deck_count))
        self.layout_segment.set_current(layout)

    def set_update_available(self, version: str | None):
        """A discreet badge next to Rec while a newer release is known (click: the announcement)."""
        self.update_button.setVisible(bool(version))
        if version:
            tip(self.update_button, tr("moum deck {version} is available", version=version))

    def set_partner(self, state: str, text: str = ""):
        """state: "off" (hidden), "searching" or "connected"."""
        self.partner_dot.setVisible(state != "off")
        self.partner_dot.set_color(theme.LOOP if state == "connected" else theme.SOFT)
        if state != "off":
            tip(self.partner_dot, text or tr("Partner PC"))

    def set_recording(self, text: str | None):
        if text == getattr(self, "_rec_text", object()):
            return   # called at 10 Hz while recording: only touch the button (and the layout) on a change
        self._rec_text = text
        if text:
            self.record_button.setText(f"■ {text}")
            self.record_button.variant = "primary"
        else:
            self.record_button.setText(tr("● Rec"))
            self.record_button.variant = "dotted"
        self.record_button.updateGeometry()
        self.record_button.update()

    def refresh_clock(self):
        self.clock_label.setText(time.strftime("%H:%M"))

    def set_master(self, name: str, buffer_text: str):
        self.master_out_value.setText(name or "-")
        self.buffer_value.setText(buffer_text or "-")
        set_label_color(self.master_out_value, theme.INK)
