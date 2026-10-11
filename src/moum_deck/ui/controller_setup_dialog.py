"""Controller Setup, v4 (`ControllerSetupV4.dc.html`): pick a control on the 2D controller
diagram, then follow the steps in the right-hand panel to calibrate it manually.

- Faders: min -> max (-> centre for tempo / crossfader). Knobs: min -> centre -> max.
- Jog: idle -> touch -> one full clockwise revolution (ticks are counted).
- Buttons / pads: a press test.

Each "Capture" records the control's current raw value. A control that has no binding
yet is found automatically while it is being moved (HID: hid_mapping.HidLearner diffs
the raw reports; MIDI: the first message it sends), so a brand-new controller can be
set up entirely from this screen. Calibrations (range, centre, dead zone, direction,
detent, jog ticks/sensitivity) are stored per controller inside its mapping in
settings.json and applied by the drivers whenever it connects (controllers/calibration.py).
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog, QGridLayout, QHBoxLayout, QMenu, QMessageBox, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from ..controllers import calibration as calib
from ..controllers.hid_driver import GenericHidDriver, enumerate_candidate_devices
from ..controllers.hid_mapping import KIND_BUTTON
from ..controllers.manager import DECK_PAIRS
from ..controllers.midi_mapping import known_default_for_port, make_target
from ..controllers.s2mk3 import PRODUCT_ID_S2MK3, VENDOR_ID_NATIVE_INSTRUMENTS, default_s2mk3_mapping
from . import theme
from .i18n import tr
from .widgets import LegendMark, dispose, Pill, Segment, Tile, TwoLineHeading, hbox, label, set_label_color, small_label

CANVAS_W, CANVAS_H = 1228, 640
NOISE_CAPTURE_SEC = 2.0
NO_DATA_WARNING_SEC = 3.0


# ---- diagram model ----------------------------------------------------------------------
@dataclass
class Part:
    pid: str
    label: str            # text drawn on the diagram
    name: str             # panel heading, line 1
    shape: str            # pill | circle_btn | pad | knob | vfader | hfader | jog
    x: float              # rect: top-left; knob/jog/circle: centre
    y: float
    w: float = 0.0        # rect size; knob/jog/circle: diameter in w
    h: float = 0.0
    targets: list[str] = field(default_factory=list)   # first = the one calibrated
    section: str = ""     # "deck0" | "deck1" | "ch0" | "ch1" | "mixer"
    variant: str = ""     # circle_btn: "cue" | "play"

    @property
    def inert(self) -> bool:
        """A physical control this app has no function for (shown greyed out)."""
        return not self.targets

    @property
    def target(self) -> str:
        return self.targets[0] if self.targets else ""

    @property
    def kind(self) -> str:
        return calib.part_kind(self.target) if self.targets else calib.PART_BUTTON

    @property
    def has_range(self) -> bool:
        return self.kind not in (calib.PART_BUTTON, calib.PART_ENCODER)

    def rect(self) -> QRectF:
        if self.shape in ("knob", "encoder", "jog", "circle_btn"):
            return QRectF(self.x - self.w / 2, self.y - self.w / 2, self.w, self.w)
        return QRectF(self.x, self.y, self.w, self.h)

    def contains(self, p: QPointF) -> bool:
        if self.shape in ("knob", "encoder", "jog", "circle_btn"):
            return math.hypot(p.x() - self.x, p.y() - self.y) <= self.w / 2 + 3
        return self.rect().adjusted(-3, -3, 3, 3).contains(p)


_CH_KNOBS = [("TRIM_GAIN", "GAIN", "Gain"), ("EQ_HIGH", "HI", "EQ high"), ("EQ_MID", "MID", "EQ mid"),
             ("EQ_LOW", "LOW", "EQ low"), ("FILTER", "FILTER", "Filter")]

LAYOUTS = ("s2mk3", "ddj400", "generic")
LAYOUT_TITLES = {"s2mk3": "Traktor Kontrol S2 MK3 layout", "ddj400": "Pioneer DDJ-400 / DDJ-FLX4 layout",
                 "generic": "Generic controller layout"}


@dataclass
class Caption:
    x: float
    y: float
    w: float
    h: float
    text: str
    px: int = 10
    weight: int = 700
    align: int = int(Qt.AlignCenter)
    color: str | None = None     # None: the current palette's MUTE (read at paint)


def _t(slot, action, payload=None):
    return make_target(str(slot), action, payload)


def _inert(pid, text, shape, x, y, w, h, sec, name="") -> Part:
    """A physical control that has no function in moum deck (drawn greyed out)."""
    return Part(pid, text, name or text.title(), shape, x, y, w, h, [], sec)


def _pads(slot, x0, y0, sec, width=308, h=40, gap=8) -> list[Part]:
    pw = (width - 3 * gap) / 4
    return [Part(f"{sec}-pad{i}", str(i + 1), f"Pad {i + 1}", "pad", x0 + (i % 4) * (pw + gap),
                 y0 + (i // 4) * (h + gap), pw, h, [_t(slot, "PAD_PRESS", i)], sec) for i in range(8)]


def _transport(slot, x, y_cue, sec) -> list[Part]:
    return [Part(f"{sec}-cue", "CUE", "Cue", "circle_btn", x + 28, y_cue, 56, 0, [_t(slot, "CUE")], sec, "cue"),
            Part(f"{sec}-play", "PLAY", "Play / pause", "circle_btn", x + 28, y_cue + 64, 56, 0,
                 [_t(slot, "PLAY_PAUSE")], sec, "play")]


def _row(slot, sec, pid, items, x0, y, w, h=26, gap=6):
    """Pills left to right. items: (action or None, label, name)."""
    out = []
    for i, (action, text, name) in enumerate(items):
        x = x0 + i * (w + gap)
        if action is None:
            out.append(_inert(f"{sec}-{pid}{i}", text, "pill", x, y, w, h, sec, name))
        else:
            out.append(Part(f"{sec}-{pid}{i}", text, name, "pill", x, y, w, h, [_t(slot, action)], sec))
    return out


def _channel_strips(filter_label="FILTER") -> list[Part]:
    parts = []
    for slot, cx in ((0, 544), (1, 684)):
        sec = f"ch{slot}"
        for i, (action, text, name) in enumerate(_CH_KNOBS):
            label = filter_label if action == "FILTER" else text
            parts.append(Part(f"{sec}-{action.lower()}", label, name, "knob", cx + 22, 136 + i * 46, 38, 0,
                              [_t(slot, action)], sec))
        parts.append(Part(f"{sec}-cue", "CUE", "Channel cue", "pill", cx - 32, 368, 64, 26,
                          [_t(slot, "PFL_TOGGLE")], sec))
        parts.append(Part(f"{sec}-fader", "", "Channel fader", "vfader", cx - 20, 408, 40, 150,
                          [_t(slot, "CHANNEL_VOLUME")], sec))
    return parts


def _common_captions(letters=("A", "B"), tempo_y=388) -> list[Caption]:
    caps = [Caption(tx - 20, tempo_y, 80, 16, "TEMPO") for tx in (24, 1164)]
    return caps


# ---- Traktor Kontrol S2 MK3 ---------------------------------------------------------------
def _s2_deck(slot, x, tempo_x) -> list[Part]:
    sec = f"deck{slot}"
    parts = _row(slot, sec, "top", [(None, "REV", "Reverse"), ("ADD_TO_PLAYLIST", "FLUX", "Flux (learn it: add loaded track to playlist)"),
                                    ("GRID_MODE", "GRID", "Grid edit (jog = move grid, SHIFT+jog = BPM)"),
                                    ("KEYLOCK_TOGGLE", "KEY", "Key lock")], x + 154, 26, 52)
    # the three endless encoders across the top of the deck (turn + push)
    parts += [
        Part(f"{sec}-browse", "BROWSE", "Browse knob", "encoder", x + 40, 92, 34, 0,
             [_t(slot, "BROWSE"), _t(slot, "LOAD")], sec),
        Part(f"{sec}-loop", "LOOP", "Loop knob", "encoder", x + 190, 92, 34, 0,
             [_t(slot, "LOOP_SIZE"), _t(slot, "LOOP_ACTIVATE")], sec),
        Part(f"{sec}-move", "MOVE", "Move knob", "encoder", x + 340, 92, 34, 0,
             [_t(slot, "MOVE"), _t(slot, "RELOOP")], sec),
    ]
    parts.append(Part(f"{sec}-jog", "", "Jog wheel", "jog", x + 190, 256, 236, 0,
                      [_t(slot, "JOG_MOVE"), _t(slot, "JOG_TOUCH")], sec))
    parts += _row(slot, sec, "shift", [("SHIFT", "SHIFT", "Shift (+ pad = delete hot cue)"),
                                       ("SYNC", "SYNC", "Sync")], x, 392, 62)
    parts += _row(slot, sec, "mode", [("PAD_MODE_HOTCUE", "HOTCUES", "Hot cue pads"),
                                      ("PAD_MODE_LOOP", "SAMPLES", "Samples button (loop pads)")], x + 180, 392, 97)
    parts += _transport(slot, x, 458, sec)
    parts += _pads(slot, x + 72, 430, sec)
    parts.append(Part(f"{sec}-tempo", "TEMPO", "Tempo fader", "vfader", tempo_x, 110, 40, 300,
                      [_t(slot, "TEMPO_FADER")], sec))
    return parts


def _s2_layout():
    parts = _s2_deck(0, 84, 24) + _s2_deck(1, 764, 1164) + _channel_strips()
    fx_names = ["Echo", "Reverb", "Flanger", "Crush"]
    parts += [Part(f"fx{i}", f"FX {i + 1}", f"FX {i + 1} · {fx_names[i]}", "pill", 490 + i * 64, 24, 56, 24,
                   [_t("G", "FX_SELECT", i)], "mixer") for i in range(4)]
    parts += [
        Part("quantize", "QUANTIZE", "Quantize (both decks)", "pill", 566, 58, 96, 24,
             [_t("G", "QUANTIZE_ALL")], "mixer"),
        Part("master", "MAIN", "Main (master) level", "knob", 500, 66, 26, 0, [_t("G", "MASTER_VOLUME")], "mixer"),
        Part("xf", "", "Crossfader", "hfader", 554, 578, 120, 40, [_t("G", "CROSSFADER")], "mixer"),
        Part("cuemix", "CUE MIX", "Cue mix", "knob", 506, 596, 30, 0, [_t("G", "HEADPHONE_MIX")], "mixer"),
        Part("phones", "PHONES", "Phones level", "knob", 722, 596, 30, 0, [_t("G", "HEADPHONE_VOLUME")], "mixer"),
    ]
    caps = _common_captions(tempo_y=418)
    push = {"browse": "push: LOAD", "loop": "push: ON/OFF", "move": "push: RELOOP"}
    for part in parts:
        key = part.pid.split("-")[-1]
        if part.shape == "encoder" and key in push:
            caps.append(Caption(part.x - 50, part.y + 32, 100, 12, push[key], px=9, weight=600))
    return parts, caps


# ---- Pioneer DDJ-400 -----------------------------------------------------------------------
def _ddj_deck(slot, x, tempo_x) -> list[Part]:
    sec = f"deck{slot}"
    parts = _row(slot, sec, "loop", [("LOOP_IN", "IN", "Loop in"), ("LOOP_OUT", "OUT", "Loop out"),
                                     ("LOOP_ACTIVATE", "4 BEAT", "4-beat loop"),
                                     ("RELOOP", "RELOOP", "Reloop / exit")], x + 108, 26, 64)
    parts.append(Part(f"{sec}-jog", "", "Jog wheel", "jog", x + 190, 212, 280, 0,
                      [_t(slot, "JOG_MOVE"), _t(slot, "JOG_TOUCH")], sec))
    mw = (380 - 3 * 6) / 4
    parts += _row(slot, sec, "mode", [("PAD_MODE_HOTCUE", "HOT CUE", "Hot cue mode"),
                                      ("PAD_MODE_LOOP", "BEAT LOOP", "Beat loop mode"),
                                      ("PAD_MODE_BEATJUMP", "BEAT JUMP", "Beat jump mode"),
                                      (None, "SAMPLER", "Sampler")], x, 368, mw)
    parts += _transport(slot, x, 436, sec)
    parts += _pads(slot, x + 72, 416, sec)
    parts.append(Part(f"{sec}-sync", "SYNC", "Beat sync", "pill", tempo_x - 4, 26, 48, 26, [_t(slot, "SYNC")], sec))
    parts.append(Part(f"{sec}-tempo", "TEMPO", "Tempo fader", "vfader", tempo_x, 80, 40, 300,
                      [_t(slot, "TEMPO_FADER")], sec))
    return parts


def _ddj_layout():
    parts = _ddj_deck(0, 84, 24) + _ddj_deck(1, 764, 1164) + _channel_strips(filter_label="CFX")
    parts += [
        Part("cuemix", "MIX", "Headphone mix", "knob", 560, 40, 30, 0, [_t("G", "HEADPHONE_MIX")], "mixer"),
        Part("browse", "BROWSE", "Rotary selector", "encoder", 614, 40, 34, 0,
             [_t("G", "BROWSE"), _t("G", "BROWSE_PRESS")], "mixer"),
        Part("phones", "LEVEL", "Headphone level", "knob", 668, 40, 30, 0, [_t("G", "HEADPHONE_VOLUME")], "mixer"),
        Part("master", "MASTER", "Master level", "knob", 614, 98, 26, 0, [_t("G", "MASTER_VOLUME")], "mixer"),
        Part("load0", "LOAD", "Load (left deck)", "pill", 488, 26, 40, 22, [_t(0, "LOAD")], "mixer"),
        Part("load1", "LOAD", "Load (right deck)", "pill", 700, 26, 40, 22, [_t(1, "LOAD")], "mixer"),
        Part("addpl0", "+LIST", "Add loaded track to playlist (left deck)", "pill", 484, 52, 48, 22,
             [_t(0, "ADD_TO_PLAYLIST")], "mixer"),
        Part("addpl1", "+LIST", "Add loaded track to playlist (right deck)", "pill", 696, 52, 48, 22,
             [_t(1, "ADD_TO_PLAYLIST")], "mixer"),
        Part("xf", "", "Crossfader", "hfader", 514, 578, 200, 40, [_t("G", "CROSSFADER")], "mixer"),
    ]
    return parts, _common_captions()


# ---- generic (every learnable target, for any other controller) --------------------------------
def _generic_deck(slot, x, tempo_x) -> list[Part]:
    sec = f"deck{slot}"
    parts = _row(slot, sec, "btn", [("GRID_MODE", "GRID", "Grid edit"), ("SHIFT", "SHIFT", "Shift"),
                                    ("LOAD", "LOAD", "Load track"),
                                    ("SYNC", "SYNC", "Sync"), ("KEYLOCK_TOGGLE", "KEY", "Key lock"),
                                    ("QUANTIZE_TOGGLE", "Q", "Quantize"), ("BPM_TAP", "TAP", "Tap"),
                                    ("ADD_TO_PLAYLIST", "+LIST", "Add loaded track to playlist")],
                 x + 380 - (8 * 42 + 7 * 4), 24, 42, h=30, gap=4)
    parts += [
        Part(f"{sec}-browse", "BROWSE", "Browse knob", "encoder", x + 22, 116, 30, 0, [_t(slot, "BROWSE")], sec),
        Part(f"{sec}-loop", "LOOP", "Loop knob", "encoder", x + 22, 184, 30, 0,
             [_t(slot, "LOOP_SIZE"), _t(slot, "LOOP_ACTIVATE")], sec),
        Part(f"{sec}-move", "MOVE", "Move knob", "encoder", x + 22, 252, 30, 0,
             [_t(slot, "MOVE"), _t(slot, "RELOOP")], sec),
    ]
    parts.append(Part(f"{sec}-jog", "", "Jog wheel", "jog", x + 216, 214, 250, 0,
                      [_t(slot, "JOG_MOVE"), _t(slot, "JOG_TOUCH")], sec))
    mw = (380 - 4 * 6) / 5
    parts += _row(slot, sec, "mode", [("PAD_MODE_HOTCUE", "HOT CUE", "Hot cue mode"),
                                      ("PAD_MODE_LOOP", "LOOP", "Loop mode"),
                                      ("PAD_MODE_BEATJUMP", "JUMP", "Beat jump mode"),
                                      ("LOOP_IN", "IN", "Loop in"), ("LOOP_OUT", "OUT", "Loop out")], x, 368, mw)
    parts += _transport(slot, x, 436, sec)
    parts += _pads(slot, x + 72, 416, sec)
    parts.append(Part(f"{sec}-tempo", "TEMPO", "Tempo fader", "vfader", tempo_x, 80, 40, 300,
                      [_t(slot, "TEMPO_FADER")], sec))
    return parts


def _generic_layout():
    parts = _generic_deck(0, 84, 24) + _generic_deck(1, 764, 1164) + _channel_strips()
    parts += [
        Part("cuemix", "CUE MIX", "Cue mix", "knob", 534, 44, 34, 0, [_t("G", "HEADPHONE_MIX")], "mixer"),
        Part("browse", "BROWSE", "Browse knob", "encoder", 614, 44, 34, 0,
             [_t("G", "BROWSE"), _t("G", "BROWSE_PRESS")], "mixer"),
        Part("phones", "PHONES", "Phones level", "knob", 694, 44, 34, 0, [_t("G", "HEADPHONE_VOLUME")], "mixer"),
        Part("quantize", "QUANT", "Quantize (both decks)", "pill", 579, 368, 70, 26,
             [_t("G", "QUANTIZE_ALL")], "mixer"),
        Part("master", "MASTER", "Master level", "knob", 614, 104, 26, 0, [_t("G", "MASTER_VOLUME")], "mixer"),
        Part("xf", "", "Crossfader", "hfader", 514, 578, 200, 40, [_t("G", "CROSSFADER")], "mixer"),
    ]
    parts += [Part(f"fx{i}", f"FX {i + 1}", f"FX {i + 1}", "pill", 584, 404 + i * 30, 60, 24,
                   [_t("G", "FX_SELECT", i)], "mixer") for i in range(4)]
    return parts, _common_captions()


def build_layout_for(layout: str) -> tuple[list[Part], list[Caption]]:
    """Parts + static captions of one controller diagram. Left deck = the controller's
    1st deck (A/C), right = 2nd (B/D); the tempo fader sits on each deck's outer edge."""
    return {"s2mk3": _s2_layout, "ddj400": _ddj_layout}.get(layout, _generic_layout)()


def layout_for_controller(kind: str | None, label: str) -> str:
    if kind == "s2mk3" or "s2 mk3" in (label or "").lower():
        return "s2mk3"
    low = (label or "").lower()
    if "ddj-400" in low or "ddj400" in low or ("ddj" in low and "flx4" in low):
        return "ddj400"   # the DDJ-FLX4 has the DDJ-400's layout
    return "generic"


def build_parts(layout: str = "generic") -> list[Part]:
    return build_layout_for(layout)[0]


def build_layout() -> list[Part]:  # legacy name
    return build_parts()


def all_part_targets(layout: str = "generic") -> list[str]:
    return [t for p in build_parts(layout) for t in p.targets]


def kind_caption(kind: str) -> str:
    return tr({calib.PART_FADER: "Fader · absolute", calib.PART_FADER_CENTRE: "Fader · absolute",
               calib.PART_KNOB: "Knob · absolute", calib.PART_JOG: "Jog · relative + touch",
               calib.PART_ENCODER: "Encoder · turn + push", calib.PART_BUTTON: "Button · momentary"}[kind])


def _tr_learning(text: str) -> str:
    """The HID learner's English progress hint, in the UI language (the learner says "Confirm";
    on this page that button is "Capture")."""
    text = text.replace("Confirm", "Capture")
    m = re.fullmatch(r"Detected (byte (\d+)|bytes (\d+)-(\d+)) - (turn it a bit more|move it end to end), then Capture", text)
    if m:
        where = (tr("byte {n}", n=m.group(2)) if m.group(2) else tr("bytes {a}-{b}", a=m.group(3), b=m.group(4)))
        tail = (tr("Detected {where} - turn it a bit more, then Capture", where=where) if m.group(5).startswith("turn")
                else tr("Detected {where} - move it end to end, then Capture", where=where))
        return tail
    return tr(text)


# ---- diagram widget -----------------------------------------------------------------------
class ControllerDiagram(QWidget):
    part_clicked = Signal(str)
    part_context = Signal(str, object)   # part id, global QPoint

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(460, 260)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.layout_name = ""
        self.parts: list[Part] = []
        self.captions: list[Caption] = []
        self.by_id: dict[str, Part] = {}
        self.selected: str | None = None
        self.set_layout("generic")
        self.status = lambda part: "none"      # "done" | "todo" | "none" (set by the page)
        self.live_value = lambda part: None    # 0..1 for the selected fader/knob, or None
        self.deck_letters = ("A", "B")
        self.deck_color = theme.S2
        self.ch_label = ("CH A", "CH B")
        self.gain_label = "GAIN"
        self.overlay = ""
        self._hover: str | None = None

    def set_layout(self, name: str):
        """Switch the drawn controller (S2 MK3 / DDJ-400 / generic)."""
        if name == self.layout_name:
            return
        self.layout_name = name
        self.parts, self.captions = build_layout_for(name)
        self.by_id = {p.pid: p for p in self.parts}
        if self.selected not in self.by_id:
            self.selected = None
        self.update()

    # geometry
    def _transform(self) -> tuple[float, float, float]:
        pad = 14
        scale = min((self.width() - 2 * pad) / CANVAS_W, (self.height() - 2 * pad) / CANVAS_H)
        return scale, (self.width() - CANVAS_W * scale) / 2, (self.height() - CANVAS_H * scale) / 2

    def _to_canvas(self, pos) -> QPointF:
        scale, ox, oy = self._transform()
        return QPointF((pos.x() - ox) / scale, (pos.y() - oy) / scale)

    def canvas_to_widget(self, x: float, y: float) -> QPointF:
        scale, ox, oy = self._transform()
        return QPointF(ox + x * scale, oy + y * scale)

    def part_at(self, pos) -> Part | None:
        p = self._to_canvas(pos)
        return next((c for c in self.parts if not c.inert and c.contains(p)), None)

    # painting
    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        scale, ox, oy = self._transform()
        painter.translate(ox, oy)
        painter.scale(scale, scale)
        body = QRectF(0, 0, CANVAS_W, CANVAS_H)
        # soft shadow (0 24px 60px rgba(60,50,40,0.16)), approximated with stacked rects
        for i in range(10, 0, -1):
            c = QColor(60, 50, 40, int(0.16 * 255 / 10))
            painter.setPen(Qt.NoPen)
            painter.setBrush(c)
            spread = i * 3.0
            painter.drawRoundedRect(body.adjusted(-spread / 2, 24 - spread / 3, spread / 2, 24 + spread / 2),
                                    40 + spread / 2, 40 + spread / 2)
        painter.setBrush(QColor(theme.TILE))
        painter.drawRoundedRect(body, 40, 40)

        # section captions
        painter.setPen(QColor(theme.INK))
        for (dx, letter) in ((84, self.deck_letters[0]), (764, self.deck_letters[1])):
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(self.deck_color))
            painter.drawEllipse(QPointF(dx + 5, 39), 5, 5)
            painter.setPen(QColor(theme.INK))
            painter.setFont(theme.font(12, 800))
            painter.drawText(QRectF(dx + 16, 24, 120, 30), Qt.AlignVCenter | Qt.AlignLeft, f"DECK {letter}")
        painter.setFont(theme.font(12, 800))
        for cx, text in ((544, self.ch_label[0]), (684, self.ch_label[1])):
            painter.drawText(QRectF(cx - 60, 92, 120, 20), Qt.AlignCenter, text)
        for cap in self.captions:
            painter.setFont(theme.font(cap.px, cap.weight))
            painter.setPen(QColor(cap.color or theme.MUTE))
            painter.drawText(QRectF(cap.x, cap.y, cap.w, cap.h), Qt.AlignmentFlag(cap.align), cap.text)

        for part in self.parts:
            self._paint_part(painter, part)
        for part in self.parts:
            self._paint_status(painter, part)

        if self.overlay:
            painter.resetTransform()
            c = QColor(theme.GROUND)
            c.setAlphaF(0.82)
            painter.setPen(Qt.NoPen)
            painter.setBrush(c)
            painter.drawRect(self.rect())
            painter.setFont(theme.font(20, 800))
            # a solid plate under the message: the diagram's labels must not run through the text
            box = painter.fontMetrics().boundingRect(self.rect().adjusted(40, 0, -40, 0),
                                                     Qt.AlignCenter | Qt.TextWordWrap, self.overlay)
            plate = QRectF(box.adjusted(-28, -18, 28, 18))
            painter.setBrush(QColor(theme.TILE))
            painter.drawRoundedRect(plate, 20, 20)
            painter.setPen(QColor(theme.INK))
            painter.drawText(box, Qt.AlignCenter | Qt.TextWordWrap, self.overlay)
        painter.end()

    def _paint_part(self, p: QPainter, part: Part):
        r = part.rect()
        hover = part.pid == self._hover
        selected = part.pid == self.selected
        if hover and not selected:
            p.setPen(QPen(QColor(theme.WELL), 6))
            p.setBrush(Qt.NoBrush)
            self._outline(p, part, 3)
        live = self.live_value(part) if selected else None
        p.setPen(Qt.NoPen)
        if part.inert:
            # present on the hardware, no function in this app
            if part.shape in ("knob", "encoder"):
                p.setBrush(QColor(theme.WELL))
                p.drawEllipse(r)
            else:
                p.setBrush(Qt.NoBrush)
                pen = QPen(QColor(theme.GROOVE), 1.2, Qt.DashLine)
                p.setPen(pen)
                p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
                p.setPen(QColor(theme.SOFT))
                p.setFont(theme.font(10, 700))
                p.drawText(r, Qt.AlignCenter, part.label)
            return
        if part.shape == "pill":
            p.setBrush(QColor(theme.RAISED))
            p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
            p.setPen(QColor(theme.INK))
            p.setFont(theme.font(11 if r.height() < 30 else 12, 700))
            p.drawText(r, Qt.AlignCenter, part.label)
        elif part.shape == "pad":
            p.setBrush(QColor(theme.PAPER))
            p.drawRoundedRect(r, 10, 10)
            p.setPen(QColor(theme.INK))
            p.setFont(theme.font(13, 600))
            p.drawText(r, Qt.AlignCenter, part.label)
        elif part.shape == "circle_btn":
            play = part.variant == "play"
            p.setBrush(QColor(theme.INK if play else theme.RAISED))
            p.drawEllipse(r)
            p.setPen(QColor(theme.PAPER if play else theme.INK))
            p.setFont(theme.font(12, 800))
            p.drawText(r, Qt.AlignCenter, part.label)
        elif part.shape == "knob":
            p.setBrush(QColor(theme.INK))
            p.drawEllipse(r)
            value = live if live is not None else 0.5
            p.save()
            p.translate(part.x, part.y)
            p.rotate((value - 0.5) * 270)
            p.setBrush(QColor(theme.PAPER))
            p.drawRoundedRect(QRectF(-1.5, -part.w / 2 + 4, 3, part.w * 0.32), 1.5, 1.5)
            p.restore()
            p.setPen(QColor(theme.INK))
            p.setFont(theme.font(10, 700))
            if part.section in ("ch0", "ch1"):
                text = self.gain_label if part.label == "GAIN" else part.label
                p.drawText(QRectF(part.x - part.w / 2 - 64, part.y - 8, 56, 16), Qt.AlignRight | Qt.AlignVCenter, text)
            else:
                p.drawText(QRectF(part.x - 40, part.y + part.w / 2 + 3, 80, 14), Qt.AlignCenter, part.label)
        elif part.shape == "encoder":
            # endless encoder: knob + a dotted ring (no end stops) + a push dot
            p.setPen(QPen(QColor(theme.GROOVE), 1.5, Qt.DotLine))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(r.adjusted(-4, -4, 4, 4))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.INK))
            p.drawEllipse(r)
            p.setBrush(QColor(theme.PAPER))
            p.drawEllipse(QPointF(part.x, part.y), 3, 3)
            p.setPen(QColor(theme.INK))
            p.setFont(theme.font(10, 800))
            p.drawText(QRectF(part.x - 50, part.y + part.w / 2 + 5, 100, 14), Qt.AlignCenter, part.label)
        elif part.shape == "jog":
            p.setBrush(QColor(theme.PLATTER))
            p.drawEllipse(r)
            p.setBrush(QColor(theme.GROUND))
            inner = part.w * 0.2
            p.drawEllipse(QPointF(part.x, part.y), inner, inner)
            p.save()
            p.translate(part.x, part.y)
            if live is not None:
                p.rotate(live * 360.0)
            p.setBrush(QColor(theme.PLATTER_MARK))
            p.drawRoundedRect(QRectF(-2, -part.w / 2 + part.w * 0.04, 4, part.w * 0.2), 2, 2)
            p.restore()
        elif part.shape in ("vfader", "hfader"):
            vertical = part.shape == "vfader"
            g = 12 if part.section != "deck0" and part.section != "deck1" else 8
            p.setBrush(QColor(theme.WELL))
            if vertical:
                p.drawRoundedRect(QRectF(r.center().x() - g / 2, r.top(), g, r.height()), g / 2, g / 2)
            else:
                p.drawRoundedRect(QRectF(r.left(), r.center().y() - 6, r.width(), 12), 6, 6)
            value = live if live is not None else 0.5
            p.setBrush(QColor(theme.INK))
            if vertical:
                y = r.bottom() - 8 - value * (r.height() - 16)
                cap = QRectF(r.center().x() - 20, y - 8, 40, 16)
                p.drawRoundedRect(cap, 5, 5)
                p.setBrush(QColor(theme.GROUND))
                p.drawRect(QRectF(r.center().x() - 9, y - 1, 18, 2))
            else:
                x = r.left() + 9 + value * (r.width() - 18)
                cap = QRectF(x - 9, r.center().y() - 16, 18, 32)
                p.drawRoundedRect(cap, 5, 5)
                p.setBrush(QColor(theme.GROUND))
                p.drawRect(QRectF(x - 1, r.center().y() - 9, 2, 18))
        if selected:
            p.setPen(QPen(QColor(theme.INK), 2))
            p.setBrush(Qt.NoBrush)
            self._outline(p, part, 5)

    @staticmethod
    def _outline(p: QPainter, part: Part, offset: float):
        r = part.rect().adjusted(-offset, -offset, offset, offset)
        if part.shape in ("knob", "encoder", "jog", "circle_btn"):
            p.drawEllipse(r)
        else:
            rad = min(r.height(), r.width()) / 2 if part.shape in ("pill",) else 12
            p.drawRoundedRect(r, rad, rad)

    def _paint_status(self, p: QPainter, part: Part):
        state = self.status(part)
        if state == "none":
            return
        r = part.rect()
        if part.shape in ("knob", "encoder", "jog", "circle_btn"):
            a = math.radians(-45)
            rad = part.w / 2
            cx, cy = part.x + rad * math.cos(a) + 4, part.y + rad * math.sin(a) - 4
        else:
            cx, cy = r.right() + 2, r.top() - 2
        size = 12 if part.shape == "jog" else 10
        if state == "done":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.INK))
            p.drawEllipse(QPointF(cx, cy), size / 2, size / 2)
        else:
            pen = QPen(QColor(theme.GROOVE), 2, Qt.DotLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx, cy), size / 2, size / 2)

    # interaction
    def mouseMoveEvent(self, event):  # noqa: N802
        part = self.part_at(event.position())
        pid = part.pid if part else None
        if pid != self._hover:
            self._hover = pid
            self.setCursor(Qt.PointingHandCursor if part else Qt.ArrowCursor)
            self.update()

    def leaveEvent(self, event):  # noqa: N802
        self._hover = None
        self.update()

    def mousePressEvent(self, event):  # noqa: N802
        part = self.part_at(event.position())
        if part is None or self.overlay:
            return
        if event.button() == Qt.LeftButton:
            self.part_clicked.emit(part.pid)
        elif event.button() == Qt.RightButton:
            self.part_context.emit(part.pid, event.globalPosition().toPoint())


# ---- step list row -------------------------------------------------------------------------
class _StepRow(QWidget):
    def __init__(self, number: int, title: str, hint: str):
        super().__init__()
        self.number = number
        self.state = "todo"      # todo | current | done
        self.value_text = ""
        self.title = label(title, 16, 700)
        self.hint = label(hint, 13, 500, theme.MUTE)
        self.hint.setWordWrap(True)
        self.value = label("", 13, 700)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self.title)
        text.addWidget(self.hint)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(60, 10, 14, 10)
        lay.addLayout(text, 1)
        lay.addWidget(self.value, 0, Qt.AlignVCenter)

    def set_state(self, state: str, value_text: str = ""):
        self.state = state
        self.value.setText(value_text)
        color = theme.INK if state != "todo" else theme.MUTE
        set_label_color(self.title, color)
        self.update()

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.state == "current":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.PAPER))
            p.drawRoundedRect(QRectF(self.rect()), 16, 16)
        c = QRectF(14, self.height() / 2 - 16, 32, 32)
        if self.state == "done":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.INK))
            p.drawEllipse(c)
            p.setPen(QColor(theme.PAPER))
            p.setFont(theme.font(15, 800))
            p.drawText(c, Qt.AlignCenter, "✓")
        else:
            p.setPen(QPen(QColor(theme.INK if self.state == "current" else theme.GROOVE), 2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c.adjusted(1, 1, -1, -1))
            p.setPen(QColor(theme.INK if self.state == "current" else theme.MUTE))
            p.setFont(theme.font(14, 700))
            p.drawText(c, Qt.AlignCenter, str(self.number))
        p.end()


class _LiveBar(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(12)
        self.fraction = 0.0

    def set_fraction(self, f: float):
        f = max(0.0, min(1.0, f))
        if abs(f - self.fraction) > 0.002:
            self.fraction = f
            self.update()

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        r = QRectF(self.rect())
        p.setBrush(QColor(theme.RAISED))
        p.drawRoundedRect(r, 6, 6)
        if self.fraction > 0:
            path = QPainterPath()
            path.addRoundedRect(r, 6, 6)
            p.setClipPath(path)
            p.setBrush(QColor(theme.INK))
            p.drawRect(QRectF(0, 0, r.width() * self.fraction, r.height()))
        p.end()


# ---- the page -------------------------------------------------------------------------------
class ControllerSetupPage(QWidget):
    done = Signal()

    def __init__(self, controller_manager, parent=None):
        super().__init__(parent)
        self.manager = controller_manager
        self._driver = None
        self._controller_id: str | None = None
        self._kind: str | None = None
        self._label = ""
        self.sel: str | None = None
        self.step = -1
        self.caps: dict[str, int | None] = {}
        self._snaps: dict[str, dict] = {}
        self._rev_before: dict | int | None = None
        self._press_baseline = 0
        self._press_was_unbound = False
        self._error = ""
        self._notice = ""      # "saved" confirmation after the last capture
        self._tested: set[tuple[str, str]] = set()
        self._options: dict[tuple[str, str], dict] = {}
        self._selected_at = time.monotonic()
        self._reports_at_select = 0

        # ---- header -----------------------------------------------------
        self.header_title = TwoLineHeading("moum deck", tr("Controller Setup"), 34, spacing_em=-0.025)
        self.header_title.setFixedWidth(360)
        self.controller_bar = QHBoxLayout()
        self.controller_bar.setSpacing(8)
        self.controller_segment: Segment | None = None
        self.register_button = Pill(tr("Register HID device…"), height=36, px=13, variant="dotted", pad=16)
        self.register_button.clicked.connect(self._on_register_menu)
        self.done_button = Pill(tr("Done"), height=44, px=15, variant="primary", pad=24)
        self.done_button.clicked.connect(self._on_done)
        header = QHBoxLayout()
        header.setContentsMargins(32, 0, 32, 0)
        header.setSpacing(24)
        header.addWidget(self.header_title)
        header.addStretch(1)
        header.addLayout(self.controller_bar)
        header.addWidget(self.register_button)
        header.addWidget(self.done_button)
        header_w = QWidget()
        header_w.setFixedHeight(104)
        header_w.setLayout(header)

        # ---- diagram area -----------------------------------------------------
        self.diagram_heading = TwoLineHeading(tr("No controller"), tr("Connect one, or register a HID device"), 30)
        self.count_label = label("", 15, 700)
        self.status_label = label("", 12, 500, theme.MUTE)
        self.status_label.setWordWrap(True)
        self.idle_button = Pill(tr("Measure idle"), height=30, px=12, variant="dotted")
        self.idle_button.clicked.connect(self._start_noise_capture)
        self.diagram = ControllerDiagram()
        self.layout_widget = self.diagram   # legacy name
        self.diagram.status = self._part_status
        self.diagram.live_value = self._part_live_fraction
        self.diagram.part_clicked.connect(self.select_part)
        self.diagram.part_context.connect(self._on_part_context)
        legend_note = label(tr("Buttons and pads have no range to calibrate; selecting one runs a press test."),
                            13, 500, theme.MUTE)
        legend_note.setWordWrap(True)
        legend_note.setMinimumWidth(120)
        legend = hbox(LegendMark("done"), label(tr("Calibrated"), 13, 500, theme.MUTE), 12,
                      LegendMark("todo"), label(tr("Not calibrated"), 13, 500, theme.MUTE), 12,
                      LegendMark("selected"), label(tr("Selected"), 13, 500, theme.MUTE), 16,
                      legend_note, spacing=6)
        legend.setStretchFactor(legend_note, 1)
        area = QVBoxLayout()
        area.setContentsMargins(12, 12, 12, 0)
        area.setSpacing(12)
        top = QHBoxLayout()
        top.addWidget(self.diagram_heading, 1)
        right = QVBoxLayout()
        right.addStretch(1)
        right.addWidget(self.count_label, 0, Qt.AlignRight)
        right.addWidget(self.idle_button, 0, Qt.AlignRight)
        top.addLayout(right)
        area.addLayout(top)
        area.addWidget(self.status_label)
        area.addWidget(self.diagram, 1)
        area.addLayout(legend)
        area_w = QWidget()
        area_w.setLayout(area)

        # ---- panel -----------------------------------------------------
        self.panel = Tile(theme.TILE, 24)
        self.panel.setMinimumWidth(400); self.panel.setMaximumWidth(556)
        self.kicker = small_label("")
        self.part_heading = TwoLineHeading(tr("Select a control"), tr("Click it on the diagram"), 30)
        self.mapping_pill = Pill("", height=24, px=12, variant="secondary", pad=10)
        self.state_pill = Pill("", height=24, px=12, variant="secondary", pad=10)
        for pl in (self.mapping_pill, self.state_pill):
            pl.setCursor(Qt.ArrowCursor)
        self.live_tile = Tile(theme.PAPER, 20)
        self.live_range_label = label("", 12, 600, theme.MUTE)
        self.live_value_label = label("—", 48, 800)
        self.live_unit_label = label(tr("raw"), 14, 600, theme.MUTE)
        self.live_bar = _LiveBar()
        lt = QVBoxLayout(self.live_tile)
        lt.setContentsMargins(20, 18, 20, 18)
        lt.setSpacing(6)
        lt.addLayout(hbox(small_label(tr("LIVE INPUT")), None, self.live_range_label))
        lt.addLayout(hbox(self.live_value_label, self.live_unit_label, None, spacing=10))
        lt.addWidget(self.live_bar)
        self.steps_layout = QVBoxLayout()
        self.steps_layout.setSpacing(4)
        self.step_rows: list[_StepRow] = []
        self.instruction_label = label("", 14, 600)
        self.instruction_label.setWordWrap(True)
        self.primary_button = Pill(tr("Start calibration"), height=48, px=15, variant="primary", pad=22)
        self.secondary_button = Pill(tr("Reset to default"), height=48, px=15, variant="secondary", pad=22)
        self.primary_button.clicked.connect(self._on_primary)
        self.secondary_button.clicked.connect(self._on_secondary)
        self.confirm_button = self.primary_button   # legacy name
        self.options_grid = QGridLayout()
        self.options_grid.setHorizontalSpacing(12)
        self.options_grid.setVerticalSpacing(10)
        self.option_segments: dict[str, Segment] = {}
        note = label(tr("Calibration is stored per controller on this computer and applied whenever the controller "
                        "connects. Reset returns the control to the factory range."), 12, 500, theme.MUTE)
        note.setWordWrap(True)

        pl = QVBoxLayout(self.panel)
        pl.setContentsMargins(28, 28, 28, 28)
        pl.setSpacing(18)
        pl.addWidget(self.kicker)
        pl.addWidget(self.part_heading)
        pl.addLayout(hbox(self.mapping_pill, self.state_pill, None, spacing=6))
        pl.addWidget(self.live_tile)
        self.steps_caption = small_label(tr("STEPS"))
        pl.addWidget(self.steps_caption)
        pl.addLayout(self.steps_layout)
        pl.addWidget(self.instruction_label)
        pl.addLayout(hbox(self.primary_button, self.secondary_button, None, spacing=8))
        self.options_caption = small_label(tr("OPTIONS"))
        pl.addWidget(self.options_caption)
        pl.addLayout(self.options_grid)
        pl.addStretch(1)
        pl.addWidget(note)

        body = QHBoxLayout()
        body.setContentsMargins(24, 0, 24, 24)
        body.setSpacing(16)
        body.addWidget(area_w, 1)
        # the panel scrolls instead of forcing the window taller than a small screen
        self.panel_scroll = QScrollArea()
        self.panel_scroll.setWidgetResizable(True)
        self.panel_scroll.setFrameShape(QScrollArea.NoFrame)
        self.panel_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.panel_scroll.setStyleSheet(
            "QScrollArea{background:transparent;} QScrollArea > QWidget > QWidget{background:transparent;}")
        self.panel_scroll.setWidget(self.panel)
        self.panel_scroll.setMinimumWidth(412)
        self.panel_scroll.setMaximumWidth(568)
        body.addWidget(self.panel_scroll, 0)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(header_w)
        root.addLayout(body, 1)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)   # runs only while shown (showEvent)
        self._populate_controllers()

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.GROUND))
        p.end()

    # ---- controllers -----------------------------------------------------
    def _populate_controllers(self):
        connected = self.manager.connected_controllers()
        while self.controller_bar.count():
            item = self.controller_bar.takeAt(0)
            if item.widget():
                dispose(item.widget())
        self.controller_segment = None
        if connected:
            items = [(cid, theme.short_controller_name(lbl)) for cid, _k, lbl in connected]
            seg = Segment(items, current=None, groove=theme.TILE, item_height=36, px=14, pad=4, item_pad=16)
            for cid, _k, lbl in connected:
                button = seg.buttons[cid]
                button.dot_color = theme.controller_color(lbl, self.manager.slot_for_controller(cid))
                button.updateGeometry()
            self.controller_segment = seg
            seg.changed.connect(self.select_controller)
            self.controller_bar.addWidget(seg)
        self.register_button.setVisible(bool(self._unregistered_devices()))
        ids = [c[0] for c in connected]
        target = self._controller_id if self._controller_id in ids else (ids[0] if ids else None)
        # Re-select (which cancels any calibration in progress and re-measures idle) only
        # when the controller or its driver actually changed - a plain re-show of the page
        # must not throw away a half-finished calibration.
        driver = self.manager.driver_for_controller(target) if target else None
        changed = target != self._controller_id or driver is not self._driver or self.sel is None
        if changed:
            self.select_controller(target, force=True)
        elif self.controller_segment is not None and target:
            self.controller_segment.set_current(target)

    def _unregistered_devices(self) -> list[dict]:
        registered = set(self.manager.settings.custom_hid_mappings)
        out = []
        for d in enumerate_candidate_devices():
            if (d["vendor_id"], d["product_id"]) == (VENDOR_ID_NATIVE_INSTRUMENTS, PRODUCT_ID_S2MK3):
                continue
            key = f"hid:{d['vendor_id']:04x}:{d['product_id']:04x}:{d.get('interface_number', -1)}"
            if key not in registered:
                out.append(d)
        return out

    def _on_register_menu(self):
        menu = QMenu(self)
        for d in self._unregistered_devices():
            name = (d.get("product_string") or tr("Unknown HID device")).strip()
            action = menu.addAction(tr("{name}  (interface {n})", name=name, n=d.get("interface_number", -1)))
            action.triggered.connect(lambda _c=False, dev=d: self.register_device(dev))
        menu.exec(self.register_button.mapToGlobal(self.register_button.rect().bottomLeft()))

    def register_device(self, device: dict) -> str:
        cid = self.manager.register_hid_device(device)
        self._populate_controllers()
        if cid in [c[0] for c in self.manager.connected_controllers()]:
            self.select_controller(cid)
        else:
            reason = self.manager.open_errors.get(cid, tr("all controller slots may be in use"))
            QMessageBox.warning(self, tr("Controller Setup"),
                                tr("Registered, but the device could not be opened:\n{reason}", reason=reason) + "\n\n"
                                + tr("Close other DJ software that might be using it, then try again."))
        return cid

    def select_controller(self, cid: str | None, force: bool = False):
        if cid == self._controller_id and not force:
            return
        self._cancel_flow()
        self._controller_id = cid
        self._driver = self.manager.driver_for_controller(cid) if cid else None
        info = next((c for c in self.manager.connected_controllers() if c[0] == cid), None)
        self._kind, self._label = (info[1], info[2]) if info else (None, "")
        if self.controller_segment is not None and cid:
            self.controller_segment.set_current(cid)
        slot = self.manager.slot_for_controller(cid) if cid else None
        letters = [theme.DECK_LETTERS[d] for d in DECK_PAIRS[slot]] if slot else ["A", "B"]
        self.diagram.deck_letters = tuple(letters)
        self.diagram.ch_label = (f"CH {letters[0]}", f"CH {letters[1]}")
        self.diagram.deck_color = theme.controller_color(self._label, slot)
        self.diagram.gain_label = "TRIM" if "ddj" in self._label.lower() else "GAIN"
        # draw this controller's own hardware layout (S2 MK3 / DDJ-400 / generic)
        self.diagram.set_layout(layout_for_controller(self._kind, self._label))
        self.diagram_heading.set_lines(self._label or tr("No controller"),
                                       tr("Click a control to calibrate it") if cid else
                                       tr("Connect one, or register a HID device"))
        self._selected_at = time.monotonic()
        self._reports_at_select = getattr(self._driver, "reports_received", 0)
        self.idle_button.setVisible(self._is_hid())
        if self._is_hid():
            self._start_noise_capture()
        if self.sel is None or self.sel not in self.diagram.by_id:
            self.sel = "deck0-play"
        self.select_part(self.sel)

    def _is_hid(self) -> bool:
        return isinstance(self._driver, GenericHidDriver)

    def _start_noise_capture(self):
        if self._is_hid():
            self._cancel_flow()
            self._driver.start_noise_capture(NOISE_CAPTURE_SEC)
            self._refresh()

    # ---- selection -----------------------------------------------------
    @property
    def part(self) -> Part | None:
        return self.diagram.by_id.get(self.sel) if self.sel else None

    def part_for_target(self, target: str) -> Part | None:
        return next((p for p in self.diagram.parts if target in p.targets), None)

    def select_part(self, pid: str):
        if pid not in self.diagram.by_id:
            return
        self._cancel_flow()
        self.sel = pid
        self.diagram.selected = pid
        self._error = ""
        self._notice = ""
        self._build_steps()
        self._build_options()
        self._refresh()

    def _opts(self, part: Part) -> dict:
        key = (self._controller_id or "", part.pid)
        if key not in self._options:
            saved = self._calibration(part) or {}
            base = calib.default_options(part.kind)
            self._options[key] = {k: saved.get(k, v) for k, v in base.items()}
        return self._options[key]

    def _build_steps(self):
        while self.steps_layout.count():
            item = self.steps_layout.takeAt(0)
            if item.widget():
                dispose(item.widget())
        self.step_rows = []
        part = self.part
        if part is None:
            return
        for i, key in enumerate(calib.STEPS[part.kind]):
            text = calib.STEP_TEXT[key]
            if isinstance(text, dict):
                text = text[calib.PART_KNOB if part.kind == calib.PART_KNOB else calib.PART_FADER]
            row = _StepRow(i + 1, tr(text[0]), tr(text[1]))
            self.step_rows.append(row)
            self.steps_layout.addWidget(row)

    def _build_options(self):
        while self.options_grid.count():
            item = self.options_grid.takeAt(0)
            if item.widget():
                dispose(item.widget())
        self.option_segments = {}
        part = self.part
        if part is None:
            return
        opts = self._opts(part)
        for row, (key, text, choices, _default) in enumerate(calib.OPTIONS.get(part.kind, [])):
            lbl = label(tr(text), 15, 600)
            lbl.setFixedWidth(130)
            items = [(repr(v), tr(t)) for v, t in choices]
            seg = Segment(items, current=repr(opts.get(key)), groove=theme.RAISED, item_height=28, px=13, pad=3,
                          item_pad=14)
            seg.changed.connect(lambda val, k=key, ch=choices: self._on_option(k, ch, val))
            self.option_segments[key] = seg
            self.options_grid.addWidget(lbl, row, 0)
            self.options_grid.addWidget(seg, row, 1, Qt.AlignLeft)

    def _on_option(self, key: str, choices, value_repr: str):
        part = self.part
        value = next(v for v, _t in choices if repr(v) == value_repr)
        self._opts(part)[key] = value
        cal = self._calibration(part)
        if cal is not None and self._driver is not None and self.step < 0:
            # already calibrated: an option change applies immediately
            cal = {**cal, key: value}
            self._driver.set_calibration(part.target, cal)
        if key == "led_test" and value and self._controller_id:
            self.manager.led_test(self._controller_id, part.target)

    # ---- state queries -----------------------------------------------------
    def _binding(self, target: str):
        if self._driver is None:
            return None
        return self._driver.mapping.binding_for_target(target)

    def _binding_text(self, target: str) -> str | None:
        b = self._binding(target)
        if b is None:
            return None
        if self._is_hid():
            return b.describe()
        return f"MIDI ch{b[0] + 1} #{b[1]}"

    def _calibration(self, part: Part) -> dict | None:
        if self._driver is None:
            return None
        return self._driver.mapping.calibrations.get(part.target)

    def _is_calibrated(self, part: Part) -> bool:
        if part.has_range:
            return self._calibration(part) is not None
        return self._binding(part.target) is not None

    def _part_status(self, part: Part) -> str:
        if self._driver is None or part.inert:
            return "none"
        if part.has_range:
            return "done" if self._is_calibrated(part) else "todo"
        return "done" if self._binding(part.target) is not None else "none"

    def _mapping_text(self, part: Part) -> str:
        b = self._binding(part.target)
        if b is None:
            return tr("Not mapped yet")
        if self._is_hid():
            rid = f"report 0x{b.report_id:02X} · " if b.report_id is not None else ""
            where = f"byte {b.byte_offset}" + (f" bit {b.bit}" if b.bit is not None and b.kind == KIND_BUTTON else "")
            return f"HID · {rid}{where}"
        ch, num = b
        is_cc = b in self._driver.mapping.cc_map
        return f"MIDI · {'CC' if is_cc else 'Note'} {num} · ch {ch + 1}"

    def _state_text(self, part: Part) -> str:
        """English key of the state (shown through tr(), compared as is)."""
        n = len(calib.STEPS[part.kind])
        if part.kind == calib.PART_ENCODER:
            if 0 <= self.step < n:
                return "Calibrating…"
            if self.step == n:
                return "Ready to save"
            return "Mapped" if self._binding(part.target) else "Not mapped"
        if part.kind == calib.PART_BUTTON:
            if self.step >= 0:
                return "Testing…"
            if (self._controller_id, part.pid) in self._tested:
                return "Press test passed"
            return "Mapped" if self._binding(part.target) else "Not tested"
        if 0 <= self.step < n:
            return "Calibrating…"
        if self.step == n:
            return "Ready to save"
        return "Calibrated" if self._is_calibrated(part) else "Not calibrated"

    def _live_raw(self, part: Part) -> int | None:
        if self._driver is None:
            return None
        if part.kind == calib.PART_ENCODER:
            if self.step == 0 and self._rev_before is not None:
                return self._jog_ticks()
            return self._driver.live_raw(part.targets[1]) if self.step == 1 else None
        if part.kind == calib.PART_JOG:
            if self.step == 2 and self._rev_before is not None:
                return self._jog_ticks()
            return self._driver.live_raw(part.targets[1]) if self.step in (0, 1) else self._driver.live_raw(part.target)
        return self._driver.live_raw(part.target)

    def _part_live_fraction(self, part: Part) -> float | None:
        if part.shape not in ("knob", "vfader", "hfader", "jog") or self._driver is None:
            return None
        raw = self._live_raw(part)
        if raw is None:
            return None
        if part.shape == "jog":
            return (raw / 400.0) % 1.0 if self.step == 2 else None
        cal = self._calibration(part)
        if cal and "raw_min" in cal:
            return calib.calibrated_unit(cal, raw)
        rng = self._driver.swept_range(part.target) or self._driver.raw_range(part.target)
        if not rng or rng[1] == rng[0]:
            return None
        v = (raw - rng[0]) / (rng[1] - rng[0])
        if part.shape == "vfader" and part.section.startswith("deck"):
            return max(0.0, min(1.0, v))
        return max(0.0, min(1.0, v))

    def _jog_ticks(self) -> int | None:
        part = self.part
        if self._is_hid():
            return self._driver.encoder_ticks(part.target, self._rev_before, self._driver.latest_reports())
        now = self._driver.live_raw(part.target)
        return None if now is None else now - int(self._rev_before or 0)

    # ---- flow -----------------------------------------------------
    def _cancel_flow(self):
        if self._driver is not None and getattr(self._driver, "is_learning", False):
            self._driver.cancel_learning()
        self.step = -1
        self.caps = {}
        self._snaps = {}
        self._rev_before = None

    def _learn(self, target: str):
        """Start auto-detecting `target`'s binding while the user moves the control."""
        if self._driver is not None and self._binding(target) is None:
            self._driver.start_learning(target)

    def _on_primary(self):
        part = self.part
        if part is None or self._driver is None:
            return
        if self._is_hid() and self._driver.is_capturing_noise:
            return
        n = len(calib.STEPS[part.kind])
        self._error = ""
        self._notice = ""
        if self.step < 0:
            self.start()
        elif self.step < n:
            self.capture()
            if self.step == n:
                # the last step was captured: save at once (a separate Save press was
                # often forgotten, and the calibration was lost)
                self.save()
        else:
            self.save()
        self._refresh()

    def start(self):
        part = self.part
        self._cancel_flow()
        self.step = 0
        if part.kind == calib.PART_BUTTON:
            self._press_baseline = self._driver.hits.get(part.target, 0)
            self._press_was_unbound = self._binding(part.target) is None
            self._learn(part.target)
            if self._opts(part).get("led_test") and self._controller_id:
                self.manager.led_test(self._controller_id, part.target, seconds=3.0)
        elif part.kind == calib.PART_ENCODER:
            self._learn(part.target)
            self._rev_before = self._driver.latest_reports() if self._is_hid() else (self._driver.live_raw(part.target) or 0)
        elif part.kind != calib.PART_JOG:
            self._learn(part.target)
        self._refresh()

    def capture(self):
        """Record the current raw value for the current step and advance."""
        part = self.part
        steps = calib.STEPS[part.kind]
        key = steps[self.step]
        if part.kind == calib.PART_JOG:
            self._capture_jog(key)
            return
        if part.kind == calib.PART_ENCODER:
            self._capture_encoder(key)
            return
        if self._is_hid():
            snap = self._driver.latest_reports()
            self._snaps[key] = snap
            self.caps[key] = self._driver.raw_from(part.target, snap) if not self._driver.is_learning else None
        else:
            value = self._driver.live_raw(part.target)
            if value is None:
                self._error = tr("No input yet - move the control on the controller, then capture.")
                return
            self.caps[key] = value
        if self.step == len(steps) - 1:
            if self._is_hid() and self._driver.is_learning:
                if not self._driver.finish_learning():
                    self._error = tr("Nothing has moved yet - move the control through its whole range, then capture again.")
                    self._cancel_flow()
                    return
                for k, snap in self._snaps.items():
                    self.caps[k] = self._driver.raw_from(part.target, snap)
        self.step += 1

    def _capture_encoder(self, key: str):
        part = self.part
        turn, press = part.targets[0], part.targets[1]
        if key == "turn":
            if self._driver.is_learning:
                if not (self._is_hid() and self._driver.finish_learning()):
                    self._driver.cancel_learning()
            if self._binding(turn) is None:
                self._error = tr("The knob did not send anything - turn it a few clicks and capture again.")
                self._cancel_flow()
                return
            self.caps["turn"] = self._jog_ticks()
            self._learn(press)   # next: push the knob (optional)
            self.step = 1
        elif key == "press":
            if self._driver.is_learning:
                self._driver.cancel_learning()
            if self._binding(press) is None:
                self._error = tr("No push detected - skipped (the knob may not be a button).")
            self.step = 2

    def _capture_jog(self, key: str):
        part = self.part
        move, touch = part.targets[0], part.targets[1]
        if key == "idle":
            self._learn(touch)
            self.caps["idle"] = self._driver.live_raw(touch)
            self.step = 1
        elif key == "touch":
            if self._is_hid() and self._driver.is_learning:
                self._driver.finish_learning()
            if self._driver.is_learning:
                self._driver.cancel_learning()
            self.caps["touch"] = self._driver.live_raw(touch)
            if self._binding(touch) is None:
                self._error = tr("No touch sensor detected - skipped. Turn the jog in the next step.")
            self._learn(move)
            self._rev_before = self._driver.latest_reports() if self._is_hid() else (self._driver.live_raw(move) or 0)
            self.step = 2
        elif key == "rev":
            if self._driver.is_learning:
                if not (self._is_hid() and self._driver.finish_learning()):
                    self._driver.cancel_learning()
            if self._binding(move) is None:
                self._error = tr("The jog did not send anything - turn it one full revolution and capture again.")
                self._cancel_flow()
                return
            ticks = self._jog_ticks()
            self.caps["rev"] = ticks
            self.step = 3

    def save(self):
        part = self.part
        kind = part.kind
        try:
            full = self._driver.swept_range(part.target)
            cal = calib.build_calibration(kind, self.caps, self._opts(part), full_range=full)
        except calib.CalibrationError as exc:
            self._error = tr(exc.template, **exc.params)
            self.step = 0
            self.caps = {}
            self._snaps = {}
            self._learn(part.target) if kind != calib.PART_JOG else None
            return
        self._driver.set_calibration(part.target, cal)
        self._cancel_flow()
        self._notice = tr("Calibration saved.")

    def _on_secondary(self):
        part = self.part
        if part is None or self._driver is None:
            return
        if self.step >= 0:
            self._cancel_flow()
        else:
            self.reset_part(part)
        self._error = ""
        self._notice = ""
        self._refresh()

    def reset_part(self, part: Part):
        """Reset to default: forget the calibration and the learned binding (the S2 MK3 and
        the built-in MIDI controllers - DDJ-400 / DDJ-FLX4 - get their default binding back
        where one exists)."""
        factory = default_s2mk3_mapping() if self._kind == "s2mk3" else None
        midi_factory = known_default_for_port(self._label) if self._kind == "midi" else None
        for target in part.targets:
            self._driver.clear_binding(target)
            if factory is not None and target in factory.bindings:
                self._driver.mapping.set_binding(target, factory.bindings[target])
            if midi_factory is not None:
                # every key of the default (one target can have several, e.g. pads per mode)
                for key, t in midi_factory.note_map.items():
                    if t == target:
                        self._driver.mapping.note_map[key] = target
                for key, t in midi_factory.cc_map.items():
                    if t == target:
                        self._driver.mapping.cc_map[key] = target
        self._driver.set_calibration(part.target, None)
        self._tested.discard((self._controller_id, part.pid))
        self._options.pop((self._controller_id or "", part.pid), None)
        self._build_options()

    def _on_part_context(self, pid: str, global_pos):
        part = self.diagram.by_id.get(pid)
        if part is None or self._driver is None:
            return
        menu = QMenu(self)
        reset = menu.addAction(tr('Reset "{name}" to default', name=part.name))
        if menu.exec(global_pos) is reset:
            self.reset_part(part)
            self._refresh()

    def _on_done(self):
        self._cancel_flow()
        self.done.emit()

    # ---- periodic refresh -----------------------------------------------------
    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        self._populate_controllers()
        self._timer.start(100)

    def _poll(self):
        driver = self._driver
        if self._controller_id and driver is not self.manager.driver_for_controller(self._controller_id):
            self._populate_controllers()   # unplugged / reconnected
            return
        connected_ids = [c[0] for c in self.manager.connected_controllers()]
        seg_ids = list(self.controller_segment.buttons) if self.controller_segment else []
        if connected_ids != seg_ids:
            self._populate_controllers()
            return
        part = self.part
        if part is not None and part.kind == calib.PART_BUTTON and self.step == 0 and driver is not None:
            pressed = driver.hits.get(part.target, 0) > self._press_baseline
            # an unmapped button passes as soon as learning has bound it
            learned = self._press_was_unbound and self._binding(part.target) is not None and not driver.is_learning
            if pressed or learned:
                self._tested.add((self._controller_id, part.pid))
                self.step = -1
        self._refresh()

    def _refresh(self):
        driver = self._driver
        capturing = self._is_hid() and driver.is_capturing_noise
        self.diagram.overlay = (tr("Hands off the controller…\nmeasuring its idle state") if capturing else
                                "" if driver is not None else tr("Connect a controller\n(or register a HID device above)"))
        self.diagram.update()
        part = self.part
        # counter: parts with a range only
        if driver is not None:
            ranged = [p for p in self.diagram.parts if p.has_range]
            done = sum(1 for p in ranged if self._is_calibrated(p))
            self.count_label.setText(tr("{done} of {total} controls calibrated", done=done, total=len(ranged)))
        else:
            self.count_label.setText("")
        self.status_label.setText(self._status_text())
        if part is None:
            return
        owner = theme.short_controller_name(self._label) if self._label else "—"
        letters = self.diagram.deck_letters
        if part.section.startswith("deck"):
            kicker = tr("DECK {letter} · {owner}", letter=letters[int(part.section[-1])], owner=owner)
        elif part.section.startswith("ch"):
            kicker = tr("MIXER · CHANNEL {letter} · {owner}", letter=letters[int(part.section[-1])], owner=owner)
        else:
            kicker = tr("MIXER · {owner}", owner=owner)
        self.kicker.setText(kicker.upper())
        self.part_heading.set_lines(part.name, kind_caption(part.kind))
        self.mapping_pill.setText(self._mapping_text(part))
        self.mapping_pill.updateGeometry()
        state = self._state_text(part)
        self.state_pill.setText(tr(state))
        self.state_pill.variant = "primary" if state in ("Calibrating…", "Ready to save", "Testing…") else "secondary"
        self.state_pill.updateGeometry()
        self.state_pill.update()

        # live input
        raw = self._live_raw(part) if driver is not None else None
        if part.kind == calib.PART_JOG and self.step == 2:
            self.live_range_label.setText(tr("Counting ticks"))
            self.live_unit_label.setText(tr("ticks"))
            self.live_value_label.setText("—" if raw is None else f"{raw:+d}")
            self.live_bar.set_fraction(abs(raw or 0) / 1024.0)
        else:
            rng = driver.raw_range(part.target if part.kind != calib.PART_JOG else part.targets[1]) if driver else None
            if rng:
                bits = max(1, int(math.ceil(math.log2(rng[1] + 1))))
                self.live_range_label.setText(tr("Raw {lo}–{hi} · {bits}-bit", lo=rng[0], hi=rng[1], bits=bits))
            else:
                self.live_range_label.setText(tr("Not mapped yet"))
            self.live_unit_label.setText(tr("raw"))
            self.live_value_label.setText("—" if raw is None else str(raw))
            self.live_bar.set_fraction(0.0 if raw is None or not rng else (raw - rng[0]) / max(1, rng[1] - rng[0]))

        # steps
        n = len(self.step_rows)
        keys = calib.STEPS[part.kind]
        for i, row in enumerate(self.step_rows):
            v = self.caps.get(keys[i])
            value_text = "" if v is None else (tr("{v} ticks", v=f"{v:+d}") if keys[i] == "rev" else str(v))
            if self.step > i or (self.step == -1 and self._is_calibrated(part) and part.has_range):
                row.set_state("done", value_text)
            elif self.step == i:
                row.set_state("current", value_text)
            else:
                row.set_state("todo", value_text)

        # buttons + instruction
        if part.kind == calib.PART_BUTTON:
            self.primary_button.setText(tr("Listening…") if self.step == 0 else tr("Start press test"))
            self.primary_button.setEnabled(self.step < 0 and driver is not None)
        elif self.step < 0:
            self.primary_button.setText(tr("Recalibrate") if self._is_calibrated(part) else tr("Start calibration"))
            self.primary_button.setEnabled(driver is not None and not capturing)
        elif self.step < n:
            self.primary_button.setText(tr("Capture"))
            self.primary_button.setEnabled(True)
        else:
            self.primary_button.setText(tr("Save calibration"))
            self.primary_button.setEnabled(True)
        self.secondary_button.setText(tr("Cancel") if self.step >= 0 else tr("Reset to default"))
        self.secondary_button.setEnabled(driver is not None)
        for b in (self.primary_button, self.secondary_button):
            b.updateGeometry()
            b.update()

        if self._error:
            self.instruction_label.setText(self._error)
            set_label_color(self.instruction_label, theme.WARNING)
        else:
            set_label_color(self.instruction_label, theme.INK)
            if driver is None:
                text = ""
            elif self._is_hid() and driver.is_learning:
                # the learner's hint says "Confirm"; on this page that button is "Capture"
                text = tr("Detecting the control… {hint}", hint=_tr_learning(driver.learning_progress()))
            elif part.kind == calib.PART_BUTTON and self.step == 0:
                text = tr("Press and release the control on the controller.")
            elif 0 <= self.step < n:
                text = tr("Do the highlighted step, then press Capture.")
            elif self.step == n:
                text = tr("All steps captured. Save to apply the calibration.")
            else:
                text = self._notice
            self.instruction_label.setText(text)
        self.options_caption.setVisible(bool(self.option_segments))

    def _status_text(self) -> str:
        driver = self._driver
        if driver is None:
            return ""
        parts = [f"{'HID' if self._is_hid() else 'MIDI'} · {self._label}"]
        received = getattr(driver, "reports_received", 0) - self._reports_at_select
        parts.append(tr("{n} messages received", n=received))
        if getattr(driver, "read_error", None):
            parts.append(tr("⚠ read error: {err}", err=driver.read_error))
        elif received == 0 and time.monotonic() - self._selected_at > NO_DATA_WARNING_SEC and self._is_hid():
            parts.append(tr("⚠ no data yet - press any button; if still nothing, replug it and close other DJ software"))
        return "  ·  ".join(parts)

    def hideEvent(self, e):  # noqa: N802
        self._timer.stop()
        self._cancel_flow()
        super().hideEvent(e)


class ControllerSetupDialog(QDialog):
    """Stand-alone window wrapper around ControllerSetupPage (the main window embeds the
    page directly; this is used when opened from the menu and in tests)."""

    def __init__(self, controller_manager, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Controller Setup"))
        self.resize(1600, 960)
        self.page = ControllerSetupPage(controller_manager, self)
        self.page.done.connect(self.accept)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.page)

    def __getattr__(self, name):
        # convenience passthrough (tests / callers written against the old dialog)
        page = self.__dict__.get("page")
        if page is None:
            raise AttributeError(name)
        return getattr(page, name)

    def done(self, result):  # noqa: N802 - Qt override
        self.page._timer.stop()
        self.page._cancel_flow()
        super().done(result)
