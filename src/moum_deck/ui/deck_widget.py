"""One deck's transport / waveform / hot-cue / loop UI (F-00, F-06, F-07, F-08, F-10,
F-11), v4 visuals. The same widget renders all four handoff variants so the main screen
can swap between 1a Columns and 1b Rows (README: 1a/1b is undecided - build the shared
parts so they can be swapped):

- "column"          DeckColumn, 2 decks  (620x440)
- "column_compact"  DeckColumn, 4 decks  (620x212)
- "row"             DeckRow, 2 decks     (1400x272)
- "row_compact"     DeckRow, 4 decks     (1400x128)

Child widgets are created once; `set_variant()` only re-lays them out, so signal
connections and state survive layout switches.
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget,
)

from .. import pad_colors
from ..audio.deck import DeckState, PITCH_RANGES
from . import theme
from .i18n import tip, tr
from .grid_bar import GridBar
from .jog_wheel import JogWheel
from .deck_drag import DeckDragFilter
from .library_widget import TRACK_MIME_TYPE, decode_track_rows
from .waveform_widget import WaveformWidget
from .widgets import (
    Badge, CircleButton, Fader, Pill, Segment, TwoLineHeading, hbox, label, set_label_color, small_label,
)

VARIANTS = ("column", "column_compact", "row", "row_compact")
# (min width, min height) per variant - below the design sizes, so smaller screens fit
MIN_SIZE = {"column": (420, 276), "column_compact": (360, 168), "row": (700, 168), "row_compact": (700, 96)}


def format_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"


def _beats_text(beats: float) -> str:
    return {0.25: "1/4", 0.5: "1/2"}.get(beats, f"{beats:g}")


class Pad(QAbstractButton):
    """Performance pad. Assigned: paper, radius 10, cue-colour 6px dot + number on top,
    name below. Unassigned: transparent with a 1.5px dashed groove border and "—".

    Mouse editing (hot cue mode, `editable`): hovering a set pad shows a small x in its
    corner that deletes the cue; Shift+click deletes too (like SHIFT+pad on a controller);
    right-click opens the cue menu."""
    delete_requested = Signal()                # the x, or Shift+click, on a set pad
    menu_requested = Signal(object)            # global QPoint of a right-click

    DELETE_SIZE = 14

    def __init__(self, index: int, parent=None):
        super().__init__(parent)
        self.editable = False      # hot cue mode: the delete x / Shift+click / menu are live
        self._hover = False
        self.setMouseTracking(True)
        self.index = index
        self.top = str(index + 1)
        self.bottom = "—"
        self.dot: str | None = None
        self.assigned = False
        self.selected = False
        self.loop_on = False       # selected loop pad of an active loop: Traktor green
        self.color: str | None = None   # pad colour scheme colour of the current mode (pad_colors.py)
        self.tone = ""             # "solid" = filled with `color` (lit), "tint" = paper tinted with it
        self.compact = False
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(40)

    def set_content(self, top: str, bottom: str, dot: str | None, assigned: bool, selected: bool = False,
                    loop_on: bool = False, color: str | None = None, tone: str = ""):
        state = (top, bottom, dot, assigned, selected, loop_on, color, tone)
        if state != (self.top, self.bottom, self.dot, self.assigned, self.selected, self.loop_on,
                     self.color, self.tone):
            (self.top, self.bottom, self.dot, self.assigned, self.selected, self.loop_on,
             self.color, self.tone) = state
            self.update()

    def _delete_rect(self) -> QRectF:
        s = self.DELETE_SIZE
        return QRectF(self.width() - s - 3, 3, s, s)

    def _shows_delete(self) -> bool:
        return self.editable and self.assigned and self._hover and self.width() >= 44

    def enterEvent(self, event):  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):  # noqa: N802
        if self.editable and self.assigned and event.button() == Qt.LeftButton and (
                event.modifiers() & Qt.ShiftModifier
                or (self._shows_delete() and self._delete_rect().adjusted(-3, -3, 3, 3).contains(event.position()))):
            self.delete_requested.emit()       # not a press: no trigger / preview
            event.accept()
            return
        if event.button() == Qt.RightButton:
            event.accept()                     # handled by contextMenuEvent
            return
        super().mousePressEvent(event)

    def contextMenuEvent(self, event):  # noqa: N802
        if self.editable:
            self.menu_requested.emit(event.globalPos())
            event.accept()
        else:
            super().contextMenuEvent(event)

    def paintEvent(self, event):  # noqa: N802
        self._paint_pad()
        if self._shows_delete():
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            r = self._delete_rect()
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.INK))
            p.drawEllipse(r)
            pen = QPen(QColor(theme.PAPER), 1.6)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            c, d = r.center(), r.width() * 0.22
            p.drawLine(c.x() - d, c.y() - d, c.x() + d, c.y() + d)
            p.drawLine(c.x() - d, c.y() + d, c.x() + d, c.y() - d)
            p.end()

    def _paint_pad(self):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        radius = 9 if self.compact else 10
        if self.color and self.tone == "solid":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(self.color))
            fg = sub = pad_colors.contrast_text(self.color)
        elif self.color and self.tone == "tint":
            p.setPen(Qt.NoPen)
            fill = pad_colors.blend(theme.PAPER, self.color, 0.32)
            p.setBrush(QColor(theme.RAISED if self.isDown() else fill))
            fg, sub = theme.INK, theme.MUTE
        elif self.selected and self.loop_on:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.LOOP))
            fg, sub = theme.LOOP_ON_TEXT, theme.LOOP_ON_TEXT
        elif self.selected:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.INK))
            fg, sub = theme.PAPER, theme.PAPER
        elif self.assigned:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.PAPER if not self.isDown() else theme.RAISED))
            fg, sub = theme.INK, theme.MUTE
        else:
            pen = QPen(QColor(theme.GROOVE), 1.5, Qt.DashLine)
            pen.setDashPattern([3, 2])
            p.setPen(pen)
            p.setBrush(QColor(theme.RAISED) if self.isDown() else Qt.NoBrush)
            fg, sub = theme.MUTE, theme.MUTE
        p.drawRoundedRect(r, radius, radius)
        h = self.height()
        x = 8 if not self.compact else 6
        top_px, bottom_px = (9, 12) if self.compact or h < 40 else (10, 13)
        if not self.assigned and not self.selected:
            p.setPen(QColor(sub))
            p.setFont(theme.font(top_px, 600))
            p.drawText(QRectF(0, 3, self.width(), h * 0.45), Qt.AlignHCenter | Qt.AlignVCenter, self.top)
            p.setFont(theme.font(bottom_px, 700))
            p.drawText(QRectF(0, h * 0.45, self.width(), h * 0.5), Qt.AlignHCenter | Qt.AlignVCenter, "—")
            p.end()
            return
        tx = x
        if self.dot:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.cue_color(self.dot)))
            p.drawEllipse(QRectF(x, h * 0.26 - 3, 6, 6))
            tx = x + 9
        p.setPen(QColor(sub))
        p.setFont(theme.font(top_px, 600))
        p.drawText(QRectF(tx, 2, self.width() - tx - 4, h * 0.48), Qt.AlignLeft | Qt.AlignVCenter, self.top)
        p.setPen(QColor(fg))
        from PySide6.QtGui import QFontMetrics
        room = self.width() - x - 4
        f = theme.font(bottom_px, 700)
        # a narrow pad steps the name down a size or two before it is cut ("Cue 2", not "Cu...")
        for px in range(bottom_px, max(9, bottom_px - 3), -1):
            f = theme.font(px, 700)
            if QFontMetrics(f).horizontalAdvance(self.bottom) <= room:
                break
        p.setFont(f)
        text = QFontMetrics(f).elidedText(self.bottom, Qt.ElideRight, room)
        if text != self.bottom and len(text.rstrip("….")) < 3:
            text = ""          # a stub like "Cu..." says nothing: the number (and colour dot) are enough
        p.drawText(QRectF(x, h * 0.44, self.width() - x - 4, h * 0.5), Qt.AlignLeft | Qt.AlignVCenter, text)
        p.end()


class DeckWidget(QWidget):
    play_pause_clicked = Signal()
    cue_clicked = Signal()          # CUE pressed
    cue_released = Signal()
    sync_clicked = Signal()
    keylock_toggled = Signal(bool)
    quantize_toggled = Signal(bool)
    grid_mode_toggled = Signal(bool)
    hotcue_clicked = Signal(int)       # hot cue pad pressed (1-8)
    hotcue_released = Signal(int)
    hotcue_delete_requested = Signal(int)          # pad's x / Shift+click (1-8)
    hotcue_menu_requested = Signal(int, object)    # right-click on a pad: (1-8, global QPoint)
    pad_mode_clicked = Signal(str)          # "hotcue" | "loop" | "beatjump"
    loop_pad_clicked = Signal(float)        # beats
    beatjump_pad_clicked = Signal(float)    # signed beats
    loop_in_clicked = Signal()
    loop_out_clicked = Signal()
    loop_halve_clicked = Signal()
    loop_double_clicked = Signal()
    beatjump_back_clicked = Signal()
    beatjump_fwd_clicked = Signal()
    tempo_changed = Signal(float)      # -1.0..1.0
    tap_clicked = Signal()
    pitch_range_clicked = Signal()
    pitch_range_selected = Signal(float)
    jog_touched = Signal(bool)
    jog_rotated = Signal(float)
    track_row_dropped = Signal(int)   # row index into the library's current track list

    LOOP_PRESETS = [0.25, 0.5, 1, 2, 4, 8, 16, 32]
    BEATJUMP_PRESETS = [-16, -8, -4, -1, 1, 4, 8, 16]

    def __init__(self, deck_letter: str, accent_color: str = theme.S2, parent=None, variant: str = "column"):
        super().__init__(parent)
        self.deck_letter = deck_letter
        self.accent_color = accent_color
        self._pad_mode = "hotcue"
        self._beatjump_size = 4.0
        self._loop_beats = 4.0
        self._loop_active = False
        self._title = ""
        self._artist = ""
        self._key = ""
        self._ctrl_text = ""
        self._warning = False
        self.variant = ""
        self.remote = False
        self.setAcceptDrops(True)
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)

        # ---- header -----------------------------------------------------
        self.badge = Badge(deck_letter, accent_color, 44)
        self.heading = TwoLineHeading(tr("No track loaded"), tr("Drop a track here"), 22, wrap_first=True)
        self.ctrl_line_label = label("", 11, 700, theme.MUTE, upper=True, spacing_em=0.04)
        self.key_tag = Pill("--", height=20, px=11, variant="secondary", pad=8)
        self.key_tag.setCursor(Qt.ArrowCursor)
        self.bpm_label = label("--", 28, 800)
        self.tempo_line_label = label("", 12, 500, theme.MUTE)
        # sync relationship: "MASTER" on the tempo leader, "SYNC → A" on a deck following A
        self.sync_tag = label("", 11, 800)
        self.sync_tag.setAlignment(Qt.AlignCenter)
        self.sync_tag.hide()
        self.sync_color_for = None        # callable(deck_id) -> identity colour, set by the window
        self._sync_key = None
        self.remain_label = label("-0:00", 24, 800)
        self.elapsed_label = label("0:00", 12, 500, theme.MUTE)
        for lbl in (self.bpm_label, self.remain_label):
            lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        for lbl in (self.tempo_line_label, self.elapsed_label):
            lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        # kept for compatibility with callers/tests that read the plain title
        self.title_label = self.heading
        self.letter_label = self.badge
        # drag the loaded track out by its letter / title (onto a playlist; ui/deck_drag.py).
        # The window sets drag_deck_id; nothing is dragged while the deck is empty.
        self.drag_deck_id: str | None = None
        self._deck_drag = DeckDragFilter(self.deck_drag_info, self)
        for w in (self.badge, self.heading):
            w.installEventFilter(self._deck_drag)

        # ---- waveforms -----------------------------------------------------
        self.overview_waveform = WaveformWidget(zoomed=False)
        self.overview_waveform.accent_color = accent_color
        self.zoom_waveform = WaveformWidget(zoomed=True)
        self.zoom_waveform.accent_color = accent_color

        # ---- toggle row -----------------------------------------------------
        self.sync_toggle = Pill(tr("SYNC"))
        self.keylock_toggle = Pill(tr("KEY LOCK"), checkable=True)
        self.quantize_toggle = Pill("Q", checkable=True)
        self.tap_button = Pill(tr("TAP"))
        self.grid_toggle = Pill(tr("GRID"), checkable=True)
        self.toggles = [self.sync_toggle, self.keylock_toggle, self.quantize_toggle, self.tap_button, self.grid_toggle]
        tip(self.sync_toggle, tr("Follow the master deck's tempo and beat (the deck that has played the longest)"))
        tip(self.keylock_toggle, tr("Key lock: change the tempo without changing the pitch"))
        tip(self.quantize_toggle, tr("Quantize: snap cues and loops to the beat grid"))
        tip(self.tap_button, tr("Tap along with the beat to set the tempo"))
        tip(self.grid_toggle, tr("Grid edit: drag the waveform or the jog to slide the beat grid (Shift = fine)"))
        # grid-edit bar: takes the place of the pads / loop row while GRID is on
        self.grid_bar = GridBar()
        self._normal_regions: list[QWidget] = []
        self.sync_toggle.clicked.connect(self.sync_clicked)
        self.keylock_toggle.toggled.connect(self.keylock_toggled)
        self.quantize_toggle.toggled.connect(self.quantize_toggled)
        self.tap_button.clicked.connect(self.tap_clicked)
        self.grid_toggle.toggled.connect(self.grid_mode_toggled)
        self.grid_toggle.toggled.connect(lambda _on: self._apply_grid_mode())

        range_items = [(f"{r}", tr("WIDE") if r >= 0.5 else f"±{int(round(r * 100))}") for r in PITCH_RANGES]
        self.range_segment = Segment(range_items, current="0.1", groove=theme.RAISED, item_height=22, px=11, pad=3, item_pad=8)
        self.range_segment.changed.connect(lambda key: self.pitch_range_selected.emit(float(key)))
        self.range_buttons = {float(k): b for k, b in self.range_segment.buttons.items()}

        # ---- loop / beat jump row -----------------------------------------------------
        self.loop_caption = small_label(tr("LOOP"))
        self.loop_in_button = Pill("IN")
        self.loop_out_button = Pill("OUT")
        self.loop_half_button = Pill("½")
        self.loop_double_button = Pill("×2")
        self.loop_in_button.clicked.connect(self.loop_in_clicked)
        self.loop_out_button.clicked.connect(self.loop_out_clicked)
        self.loop_half_button.clicked.connect(self.loop_halve_clicked)
        self.loop_double_button.clicked.connect(self.loop_double_clicked)
        self.loop_status_label = label(tr("Loop {beats} beats · {state}", beats="4", state=tr("off")), 12, 500, theme.INK)
        self.beatjump_caption = small_label(tr("BEAT JUMP"))
        self.beatjump_back_button = CircleButton("◀", 28, 11)
        self.beatjump_fwd_button = CircleButton("▶", 28, 11)
        self.beatjump_label = label(tr("{n} beats", n=4), 12, 500)
        self.beatjump_back_button.clicked.connect(self.beatjump_back_clicked)
        self.beatjump_fwd_button.clicked.connect(self.beatjump_fwd_clicked)

        # ---- transport / pads / tempo -----------------------------------------------------
        self.jog_wheel = JogWheel(accent_color=accent_color)
        self.jog_wheel.touched.connect(self.jog_touched)
        self.jog_wheel.rotated.connect(self.jog_rotated)
        self.cue_button = CircleButton("CUE", 84, 15, "raised")
        self.play_button = CircleButton("PLAY", 84, 15, "play")
        self.cue_button.pressed.connect(self.cue_clicked)
        self.cue_button.released.connect(self.cue_released)
        self.play_button.clicked.connect(self.play_pause_clicked)

        self.mode_segment = Segment([("hotcue", tr("HOT CUE")), ("loop", tr("LOOP")), ("beatjump", tr("BEAT JUMP"))],
                                    current="hotcue", groove=theme.RAISED, item_height=22, px=11, pad=3, item_pad=9)
        self.mode_segment.changed.connect(self._on_pad_mode_clicked)
        self.mode_buttons = self.mode_segment.buttons

        self.pad_buttons: list[Pad] = []
        for i in range(8):
            pad = Pad(i)
            pad.editable = True                 # starts in HOT CUE mode
            tip(pad, tr("Hot cue: click an empty pad to set it at the playhead, click a set pad to "
                        "jump / preview. Shift+click or the x in the corner deletes it; right-click to "
                        "move, rename or recolour."))
            pad.pressed.connect(lambda idx=i: self._on_pad_clicked(idx))
            pad.released.connect(lambda idx=i: self._on_pad_released(idx))
            pad.delete_requested.connect(lambda idx=i: self.hotcue_delete_requested.emit(idx + 1))
            pad.menu_requested.connect(lambda pos, idx=i: self.hotcue_menu_requested.emit(idx + 1, pos))
            self.pad_buttons.append(pad)

        self.tempo_slider = Fader(Qt.Vertical, 0.5, groove_w=6, cap=(32, 16), center_line=True)
        self.tempo_slider.valueChanged.connect(lambda v: self.tempo_changed.emit((0.5 - v) * 2.0))
        self.tempo_caption = small_label(tr("TEMPO"))
        self.tempo_caption.setStyleSheet(f"color:{theme.MUTE}; background:transparent;")

        # parking spot for widgets a variant doesn't use
        self._stash = QWidget(self)
        self._stash.hide()
        self._body: QWidget | None = None
        self.set_variant(variant)

    # ---- variants -----------------------------------------------------
    def _all_children(self) -> list[QWidget]:
        return [self.badge, self.heading, self.ctrl_line_label, self.key_tag, self.bpm_label, self.tempo_line_label,
                self.sync_tag, self.remain_label, self.elapsed_label, self.overview_waveform, self.zoom_waveform, *self.toggles,
                self.range_segment, self.loop_caption, self.loop_in_button, self.loop_out_button,
                self.loop_half_button, self.loop_double_button, self.loop_status_label, self.beatjump_caption,
                self.beatjump_back_button, self.beatjump_fwd_button, self.beatjump_label, self.jog_wheel,
                self.cue_button, self.play_button, self.mode_segment, *self.pad_buttons, self.tempo_slider,
                self.tempo_caption, self.grid_bar]

    def set_remote(self, on: bool):
        """A deck of the partner PC (shown while it is connected): every control is off - it is played on the
        partner's PC - except SYNC, which lines one of our decks up with it. Drops and drags are off too."""
        self.remote = on
        self.setAcceptDrops(not on)
        keep = (self.badge, self.heading, self.ctrl_line_label, self.key_tag, self.bpm_label, self.tempo_line_label,
                self.sync_tag, self.remain_label, self.elapsed_label)
        for w in self._all_children():
            if w not in keep:
                w.setEnabled(not on)
        self.sync_toggle.setEnabled(True)
        self.sync_toggle.setToolTip(tr("Line one of your decks up with this deck") if on else "")

    def set_variant(self, variant: str):
        if variant == self.variant:
            return
        assert variant in VARIANTS, variant
        self.variant = variant
        for w in self._all_children():
            w.setParent(self._stash)
        old = self._body
        body = QWidget(self)
        builder = {"column": self._build_column, "column_compact": self._build_column_compact,
                   "row": self._build_row, "row_compact": self._build_row_compact}[variant]
        self._normal_regions = []
        builder(body)
        outer = self.layout()
        if outer is None:
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
        if old is not None:
            outer.removeWidget(old)
            old.deleteLater()
        outer.addWidget(body)
        body.show()
        self._body = body
        for w in self._all_children():
            if w.parent() is not self._stash:
                w.show()
        # Explicit minimums (smaller than the full-size layout needs) so the window fits
        # screens narrower/shorter than the 1920x1080 design; resizeEvent then trims
        # captions/padding to fit (see _apply_density).
        body.setMinimumSize(1, 1)
        self.setMinimumSize(*MIN_SIZE[variant])
        self._density = None
        self._apply_density()
        self._apply_grid_mode()
        self._refresh_texts()
        self.update()

    def _grid_slot(self, normal: QWidget, *, wide: bool, height: int, px: int, pad: int):
        """This variant's region that GRID mode swaps for the grid-edit bar."""
        self._normal_regions.append(normal)
        self.grid_bar.set_wide(wide)
        self.grid_bar.set_metrics(height, px, pad)

    def _apply_grid_mode(self):
        """GRID on: the grid-edit bar replaces the pads / loop row; off: back to normal."""
        on = self.grid_toggle.isChecked()
        for region in self._normal_regions:
            region.setVisible(not on)
        self.grid_bar.setVisible(on)

    def grid_bar_visible(self) -> bool:
        return not self.grid_bar.isHidden()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._apply_density()

    def _apply_density(self):
        """Progressively trim the deck when it gets less room than the design size."""
        if self.variant == "column_compact":
            self._apply_density_compact()
            return
        if self.variant == "row_compact":
            self._apply_density_row_compact()
            return
        if self.variant not in ("column", "row"):
            return
        w, h = self.width(), self.height()
        narrow = w < (600 if self.variant == "column" else 1150)
        tight = w < (520 if self.variant == "column" else 1000)
        short = h < 420 if self.variant == "column" else h < 236
        tiny = self.variant == "column" and h < 330      # 1366x768 screens: library keeps more rows
        row_d = max(44, min(88, (h - 84) // 2)) if self.variant == "row" else 0
        state = (narrow, tight, short, tiny, row_d)
        if state == self._density:
            return
        self._density = state
        if row_d:
            # a short row (laptop screens): CUE / PLAY shrink so both circles stay inside the card
            self.cue_button.set_diameter(row_d, 15 if row_d >= 80 else 13)
            self.play_button.set_diameter(row_d, 15 if row_d >= 80 else 13)
        self.keylock_toggle.setText(tr("KEY") if narrow else tr("KEY LOCK"))
        if self.variant == "column" and self.ctrl_line_label.parent() is not self._stash:
            # the title needs the room more; controller + state are in the header too
            self.ctrl_line_label.setVisible(not narrow)
        for cap in (self.loop_caption, self.beatjump_caption):
            if cap.parent() is not self._stash:
                cap.setVisible(not narrow)
        for lbl in (self.loop_status_label, self.beatjump_label):
            if lbl.parent() is not self._stash:
                lbl.setVisible(not tight and not (short and self.variant == "row"))
        if self.variant == "row":
            self._apply_row(narrow, short)
        pill_pad = 7 if narrow else None
        for b in [*self.toggles, self.loop_in_button, self.loop_out_button, self.loop_half_button,
                  self.loop_double_button]:
            b._pad = pill_pad if pill_pad is not None else max(8, int(b._h * 0.45))
            b.updateGeometry()
        for seg in (self.range_segment, self.mode_segment):
            for b in seg.buttons.values():
                b._pad = 5 if narrow else (8 if seg is self.range_segment else 9)
                b.updateGeometry()
        if self.variant == "column":
            d = 50 if tiny else (64 if short else 84)
            self.cue_button.set_diameter(d, 12 if tiny else (13 if short else 15))
            self.play_button.set_diameter(d, 12 if tiny else (13 if short else 15))
            self.overview_waveform.setFixedHeight(26 if tiny else (34 if short else 48))
            lay = self._body.layout() if self._body is not None else None
            if lay is not None:
                m = 14 if tiny else 20
                lay.setContentsMargins(m, m, m, m)
                lay.setSpacing(6 if tiny else 10)
            for pad in self.pad_buttons:
                pad.setFixedHeight(32 if tiny else 40)
            self._column_tp.setSpacing(6 if tiny else 12)
            # narrow cards (1366 px screens): the big BPM / time give the title some room
            self.bpm_label.setFont(theme.font(24 if narrow else 28, 800))
            self.remain_label.setFont(theme.font(20 if narrow else 24, 800))
            self.heading.set_px(18 if tiny else 22)
            self.badge.set_size(36 if tiny else 44)

    def _apply_density_row_compact(self):
        """4-deck rows. Below ~1000 px of width (1366 px screens) the jog wheel, the info column
        and the gaps shrink so the zoom waveform keeps its width; the pads always fit the row's
        height (two rows of four)."""
        h = self.height()
        d = max(30, min(46, (h - 12 - 4) // 2))      # both circles stay inside the card
        narrow = self.width() < 1000
        pad_h = max(24, min(48, (h - 12 - 6) // 2))      # two rows of pads inside the card
        state = ("row_compact", d, narrow, pad_h)
        if state == self._density:
            return
        self._density = state
        self.cue_button.set_diameter(d, 11, d)
        self.play_button.set_diameter(d, 11, d)
        for pad in self.pad_buttons:
            pad.setFixedHeight(pad_h)
        self._row_lay.setContentsMargins(*(10, 6, 10, 6) if narrow else (12, 6, 12, 6))
        self._row_lay.setSpacing(12 if narrow else 20)
        self._row_info_w.setFixedWidth(200 if narrow else 220)
        self.jog_wheel.max_size = 72 if narrow else 104
        self.jog_wheel.setMinimumWidth(64 if narrow else 96)
        self.jog_wheel.setMaximumWidth(72 if narrow else 104)
        self._row_ctl_w.setMinimumWidth(290 if narrow else 330)

    def _apply_row(self, narrow: bool, short: bool):
        """2-deck rows. Narrow (1366 px screens): smaller jog wheel, info and control columns
        and gaps, so the zoom waveform keeps its width. Short (below ~236 px of height): smaller
        badge, title and figures, the loop read-out gives way, so the info column fits."""
        self._row_lay.setContentsMargins(*(14,) * 4 if (narrow or short) else (20,) * 4)
        self._row_lay.setSpacing(12 if narrow else 20)
        self._row_info_w.setFixedWidth(210 if narrow else 234)
        # (9 px is the layouts' default margin, kept at full size)
        trim = narrow or short
        self._row_info.setContentsMargins(*(0, 0, 0, 0) if trim else (9, 9, 9, 9))
        self._row_ctl.setContentsMargins(*(0, 0, 0, 0) if trim else (9, 9, 9, 9))
        self.jog_wheel.max_size = 112 if narrow else 232
        self.jog_wheel.setMinimumWidth(90 if narrow else 120)
        self.jog_wheel.setMaximumWidth(112 if narrow else 232)
        self._row_ctl_w.setMinimumWidth(320 if narrow else 340)
        self._row_info.setSpacing(3 if short else 6)
        self.badge.set_size(32 if short else 40)
        self.heading.set_px(18 if short else 22)
        self.bpm_label.setFont(theme.font(20 if short else 22, 800))
        self.remain_label.setFont(theme.font(18 if short else 20, 800))
        for pad in self.pad_buttons:      # two pad rows must fit the card, down to MIN_SIZE["row"]
            pad.setFixedHeight(28 if short and self.height() < 190 else (34 if short else 40))

    def _apply_density_compact(self):
        """4-deck column cards below ~470 px (1366 px screens): the controller line and the key
        tag give way, the jog wheel shrinks, so BPM / time / toggles are never cut. Below ~200 px
        of height the margins, gaps and pads tighten the same way."""
        narrow = self.width() < 470
        trim = narrow or self.height() < 200
        state = ("compact", narrow, trim)
        if state == self._density:
            return
        self._density = state
        self.ctrl_line_label.setVisible(not narrow)
        self.key_tag.setVisible(not narrow)
        self.jog_wheel.setMinimumWidth(56 if narrow else 100)
        self.jog_wheel.setMaximumWidth(72 if narrow else 184)
        lay = self._body.layout() if self._body is not None else None
        if lay is not None:
            lay.setContentsMargins(*(8, 8, 8, 8) if trim else (14, 14, 14, 14))
            lay.setSpacing(10 if trim else 14)
        right = getattr(self, "_compact_right", None)
        if right is not None:
            right.setSpacing(4 if trim else 7)
        for pad in self.pad_buttons:
            pad.setFixedHeight(30 if trim else 36)
        for btn in (self.cue_button, self.play_button):
            btn.set_diameter(34 if trim else 38, 11, 32 if trim else 36)
        for b in [*self.toggles]:
            b._pad = 6 if narrow else max(8, int(b._h * 0.45))
            b.updateGeometry()

    def _style(self, *, badge: int, title: int, bpm: int, remain: int, sub: int, pill_h: int, pill_px: int):
        self.badge.set_size(badge)
        self.heading.set_px(title)
        self.bpm_label.setFont(theme.font(bpm, 800))
        self.remain_label.setFont(theme.font(remain, 800))
        for lbl in (self.tempo_line_label, self.elapsed_label):
            lbl.setFont(theme.font(sub, 500))
        for b in [*self.toggles, self.loop_in_button, self.loop_out_button, self.loop_half_button, self.loop_double_button]:
            b.setFixedHeight(pill_h)
            b._h = pill_h
            b._font = theme.font(pill_px, 700)
            b._pad = max(8, int(pill_h * 0.45))
            b.updateGeometry()

    def _pads_grid(self, height: int, gap: int, compact: bool) -> QGridLayout:
        grid = QGridLayout()
        grid.setSpacing(gap)
        grid.setContentsMargins(0, 0, 0, 0)
        for i, pad in enumerate(self.pad_buttons):
            pad.setFixedHeight(height)
            pad.compact = compact
            grid.addWidget(pad, i // 4, i % 4)
        return grid

    def _tempo_col(self, width: int, caption: bool) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(4)
        col.setContentsMargins(0, 0, 0, 0)
        self.tempo_slider.cap = (min(32, width), 16 if width >= 26 else 12)
        self.tempo_slider.setFixedWidth(width)
        col.addWidget(self.tempo_slider, 1, Qt.AlignHCenter)
        if caption:
            self.tempo_caption.setFont(theme.font(10, 700))
            col.addWidget(self.tempo_caption, 0, Qt.AlignHCenter)
        return col

    def _header_right(self, stacked_ctrl: bool) -> QHBoxLayout:
        bpm_col = QVBoxLayout()
        bpm_col.setSpacing(0)
        bpm_col.addWidget(self.bpm_label)
        bpm_col.addLayout(hbox(None, self.sync_tag, self.tempo_line_label, spacing=6))
        remain_col = QVBoxLayout()
        remain_col.setSpacing(0)
        remain_col.addWidget(self.remain_label)
        remain_col.addWidget(self.elapsed_label)
        row = QHBoxLayout()
        row.setSpacing(16)
        if stacked_ctrl:
            ctrl_col = QVBoxLayout()
            ctrl_col.setSpacing(4)
            ctrl_col.addWidget(self.ctrl_line_label, 0, Qt.AlignRight)
            ctrl_col.addWidget(self.key_tag, 0, Qt.AlignRight)
            row.addLayout(ctrl_col)
        row.addLayout(bpm_col)
        row.addLayout(remain_col)
        return row

    def _build_column(self, body: QWidget):
        self._style(badge=44, title=22, bpm=28, remain=24, sub=12, pill_h=28, pill_px=12)
        self.cue_button.set_diameter(84, 15)
        self.play_button.set_diameter(84, 15)
        self.jog_wheel.max_size = 200
        self.overview_waveform.setFixedHeight(48)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(self.badge, 0, Qt.AlignVCenter)
        head.addWidget(self.heading, 1)
        head.addLayout(self._header_right(stacked_ctrl=True))
        lay.addLayout(head)
        lay.addWidget(self.overview_waveform)
        lay.addLayout(hbox(*self.toggles, None, self.range_segment, spacing=6))
        loop_row = QWidget()
        loop_row.setLayout(hbox(self.loop_caption, 4, self.loop_in_button, self.loop_out_button, self.loop_half_button,
                                self.loop_double_button, 6, self.loop_status_label, None, self.beatjump_caption, 4,
                                self.beatjump_back_button, self.beatjump_label, self.beatjump_fwd_button, spacing=6))
        lay.addWidget(loop_row)
        lay.addWidget(self.grid_bar)
        self._grid_slot(loop_row, wide=True, height=24, px=11, pad=9)

        bottom = QHBoxLayout()
        bottom.setSpacing(16)
        bottom.addWidget(self.jog_wheel, 0)
        self.jog_wheel.setMinimumWidth(90)
        self.jog_wheel.setMaximumWidth(200)
        tp = QVBoxLayout()
        tp.setSpacing(12)
        self._column_tp = tp
        tp.addStretch(1)
        tp.addWidget(self.cue_button)
        tp.addWidget(self.play_button)
        tp.addStretch(1)
        bottom.addLayout(tp)
        pads = QVBoxLayout()
        pads.setSpacing(8)
        pads.addStretch(1)
        pads.addWidget(self.mode_segment, 0, Qt.AlignLeft)
        pads.addLayout(self._pads_grid(40, 6, False))
        pads.addStretch(1)
        bottom.addLayout(pads, 1)
        bottom.addLayout(self._tempo_col(32, True))
        lay.addLayout(bottom, 1)

    def _build_column_compact(self, body: QWidget):
        self._style(badge=30, title=15, bpm=18, remain=18, sub=11, pill_h=22, pill_px=11)
        self.cue_button.set_diameter(38, 11, 36)
        self.play_button.set_diameter(38, 11, 36)
        self.jog_wheel.max_size = 184
        self.overview_waveform.setFixedHeight(22)
        lay = QHBoxLayout(body)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(14)
        self.jog_wheel.setMinimumWidth(100)
        self.jog_wheel.setMaximumWidth(184)
        lay.addWidget(self.jog_wheel)
        right = QVBoxLayout()
        right.setSpacing(7)
        self._compact_right = right
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(self.badge, 0, Qt.AlignVCenter)
        head.addWidget(self.heading, 1)
        head.addWidget(self.key_tag, 0, Qt.AlignVCenter)
        head.addLayout(self._header_right(stacked_ctrl=False))
        right.addLayout(head)
        right.addWidget(self.overview_waveform)
        self.ctrl_line_label.setFont(theme.font(10, 700))
        right.addLayout(hbox(self.sync_toggle, self.keylock_toggle, self.quantize_toggle, self.tap_button,
                             self.grid_toggle, self.sync_tag, None, self.ctrl_line_label, spacing=5))
        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        tp = QVBoxLayout()
        tp.setSpacing(6)
        tp.addWidget(self.cue_button)
        tp.addWidget(self.play_button)
        bottom.addLayout(tp)
        pads_w = QWidget()
        pads_w.setLayout(self._pads_grid(36, 6, True))
        bottom.addWidget(pads_w, 1)
        bottom.addWidget(self.grid_bar, 1)
        self._grid_slot(pads_w, wide=False, height=20, px=10, pad=6)
        bottom.addLayout(self._tempo_col(22, False))
        right.addLayout(bottom, 1)
        lay.addLayout(right, 1)
        self.keylock_toggle.setText(tr("KEY"))

    def _build_row(self, body: QWidget):
        self._style(badge=40, title=22, bpm=22, remain=20, sub=12, pill_h=26, pill_px=12)
        self.keylock_toggle.setText(tr("KEY LOCK"))
        self.cue_button.set_diameter(88, 15)
        self.play_button.set_diameter(88, 15)
        self.jog_wheel.max_size = 232
        self.overview_waveform.setFixedHeight(40)
        lay = QHBoxLayout(body)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(20)
        self._row_lay = lay

        info = QVBoxLayout()
        info.setSpacing(6)
        self._row_info = info
        info.addLayout(hbox(self.badge, self.ctrl_line_label, None, spacing=10))
        info.addWidget(self.heading)
        bpm_row = QHBoxLayout()
        bpm_row.setSpacing(8)
        bpm_row.addWidget(self.bpm_label)
        bpm_row.addWidget(self.tempo_line_label)
        bpm_row.addStretch(1)
        bpm_row.addWidget(self.remain_label)
        info.addLayout(bpm_row)
        info.addLayout(hbox(self.key_tag, self.sync_tag, self.elapsed_label, None, spacing=8))
        info.addWidget(self.range_segment, 0, Qt.AlignLeft)
        info.addWidget(self.loop_status_label)
        info.addStretch(1)
        info_w = QWidget()
        info_w.setFixedWidth(234)
        info_w.setLayout(info)
        self._row_info_w = info_w
        lay.addWidget(info_w)
        self.jog_wheel.setMinimumWidth(120)
        self.jog_wheel.setMaximumWidth(232)
        lay.addWidget(self.jog_wheel)
        wave = QVBoxLayout()
        wave.setSpacing(8)
        wave.addWidget(self.zoom_waveform, 1)
        wave.addWidget(self.overview_waveform)
        lay.addLayout(wave, 1)

        ctl = QVBoxLayout()
        ctl.setSpacing(10)
        self._row_ctl = ctl
        tog = QHBoxLayout()
        tog.setSpacing(6)
        for b in self.toggles:
            tog.addWidget(b, 1)
        ctl.addLayout(tog)
        grid = QHBoxLayout()
        grid.setSpacing(14)
        tp = QVBoxLayout()
        tp.setSpacing(8)
        tp.addWidget(self.cue_button)
        tp.addWidget(self.play_button)
        grid.addLayout(tp)
        pads = QVBoxLayout()
        pads.setSpacing(8)
        pads.addWidget(self.mode_segment, 0, Qt.AlignLeft)
        pads.addLayout(self._pads_grid(40, 6, False))
        pads.addStretch(1)
        pads_w = QWidget()
        pads_w.setLayout(pads)
        grid.addWidget(pads_w, 1)
        grid.addWidget(self.grid_bar, 1)
        self._grid_slot(pads_w, wide=False, height=22, px=11, pad=7)
        grid.addLayout(self._tempo_col(26, False))
        ctl.addLayout(grid, 1)
        ctl_w = QWidget()
        ctl_w.setMinimumWidth(340); ctl_w.setMaximumWidth(430)
        ctl_w.setLayout(ctl)
        self._row_ctl_w = ctl_w
        lay.addWidget(ctl_w)

    def _build_row_compact(self, body: QWidget):
        # heading (two lines) + BPM line + toggles must fit the row's height: a 15 px title,
        # 12 px margins and 4 px spacing needed more than the row has, so Qt squeezed the
        # BPM line into the artist line
        self._style(badge=28, title=14, bpm=15, remain=15, sub=11, pill_h=20, pill_px=10)
        self.keylock_toggle.setText(tr("KEY"))
        self.cue_button.set_diameter(46, 11)
        self.play_button.set_diameter(46, 11)
        self.jog_wheel.max_size = 104
        self.overview_waveform.setFixedHeight(18)
        lay = QHBoxLayout(body)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(20)
        self._row_lay = lay
        info = QVBoxLayout()
        info.setSpacing(1)
        info.addLayout(hbox(self.badge, self.heading, self.sync_tag, spacing=8))
        bpm_row = QHBoxLayout()
        bpm_row.setSpacing(6)
        bpm_row.addWidget(self.bpm_label)
        bpm_row.addWidget(self.tempo_line_label)
        bpm_row.addStretch(1)
        bpm_row.addWidget(self.remain_label)
        info.addLayout(bpm_row)
        info.addLayout(hbox(self.sync_toggle, self.keylock_toggle, self.quantize_toggle, self.tap_button,
                            self.grid_toggle, spacing=4))
        info_w = QWidget()
        info_w.setFixedWidth(220)
        info_w.setLayout(info)
        self._row_info_w = info_w
        lay.addWidget(info_w)
        self.jog_wheel.setMinimumWidth(96)
        self.jog_wheel.setMaximumWidth(104)
        lay.addWidget(self.jog_wheel)
        wave = QVBoxLayout()
        wave.setSpacing(4)
        wave.addWidget(self.zoom_waveform, 1)
        wave.addWidget(self.overview_waveform)
        lay.addLayout(wave, 1)
        grid = QHBoxLayout()
        grid.setSpacing(12)
        tp = QVBoxLayout()
        tp.setSpacing(4)
        tp.addWidget(self.cue_button)
        tp.addWidget(self.play_button)
        self.cue_button.set_diameter(46, 11, 48)
        self.play_button.set_diameter(46, 11, 48)
        grid.addLayout(tp)
        pads_w = QWidget()
        pads_w.setLayout(self._pads_grid(48, 6, True))
        grid.addWidget(pads_w, 1)
        grid.addWidget(self.grid_bar, 1)
        self._grid_slot(pads_w, wide=False, height=20, px=10, pad=5)
        grid.addLayout(self._tempo_col(26, False))
        grid.setContentsMargins(0, 0, 0, 0)       # the pads get the row's whole height
        ctl_w = QWidget()
        ctl_w.setMinimumWidth(330); ctl_w.setMaximumWidth(430)
        ctl_w.setLayout(grid)
        self._row_ctl_w = ctl_w
        lay.addWidget(ctl_w)

    # ---- painting -----------------------------------------------------
    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.TILE))
        p.drawRoundedRect(QRectF(self.rect()), 24, 24)
        p.end()

    # ---- public setters -----------------------------------------------------
    def set_controller_line(self, text: str, warning: bool = False):
        if (text, warning) == (self._ctrl_text, self._warning):
            return
        self._ctrl_text, self._warning = text, warning
        self.ctrl_line_label.setText(text.upper())
        color = theme.WARNING if warning else theme.MUTE
        set_label_color(self.ctrl_line_label, color)
        set_label_color(self.remain_label, theme.WARNING if warning else theme.INK)

    def set_accent_color(self, color: str):
        self.accent_color = color
        self.badge.set_color(color)
        self.overview_waveform.accent_color = color
        self.zoom_waveform.accent_color = color
        self.jog_wheel.accent_color = color

    def set_track_info(self, title: str, artist: str, musical_key: str = "", art_color: str | None = None,
                       art_path: str | None = None):
        self._title, self._artist, self._key = title, artist, musical_key
        for w in (self.badge, self.heading):
            w.setCursor(Qt.OpenHandCursor if title else Qt.ArrowCursor)
        self.badge.setToolTip(tr("Drag onto a playlist to add this track.") if title else "")
        self.heading.set_hint(tr("Drag onto a playlist to add this track.") if title else "")
        if art_color:
            self.jog_wheel.art_color = art_color
        self.jog_wheel.set_art_path(art_path)
        self._refresh_texts()

    def set_loop_info(self, beats: float | None, active: bool):
        if beats:
            self._loop_beats = beats
        self._loop_active = active
        self.loop_status_label.setText(tr("Loop {beats} beats · {state}", beats=_beats_text(self._loop_beats),
                                          state=tr("on") if active else tr("off")))
        self._paint_loop_state()

    def _paint_loop_state(self):
        """An active loop is green (Traktor): the size read-out and the LOOP caption."""
        on = self._loop_active
        set_label_color(self.loop_status_label, theme.LOOP_TEXT if on else theme.INK)
        set_label_color(self.loop_caption, theme.LOOP_TEXT if on else theme.MUTE)
        self.loop_status_label.setFont(theme.font(12, 800 if on else 500))

    def _refresh_texts(self):
        if self._title:
            self.heading.set_lines(self._title, self._artist or " ")
        else:
            self.heading.set_lines(tr("No track loaded"), tr("Drop a track here"))
        self.key_tag.setText(self._key or "--")
        self.key_tag.updateGeometry()
        if self.variant == "row":
            self.ctrl_line_label.setFont(theme.font(11, 700))
        elif self.variant == "column":
            self.ctrl_line_label.setFont(theme.font(11, 700))

    def _refresh_sync_tag(self, state: DeckState):
        """MASTER on the deck the synced decks follow, "SYNC → A" (in A's identity colour)
        on a synced deck; nothing on an unsynced one."""
        master = getattr(state, "sync_master", None)
        if getattr(state, "is_sync_master", False):
            text, color = "MASTER", theme.INK
        elif master:
            text = f"SYNC → {theme.DECK_LETTERS.get(master, master)}"
            color = self.sync_color_for(master) if self.sync_color_for else theme.INK
            if not color or color == theme.GROOVE:
                color = theme.INK
        else:
            text = color = ""
        key = (text, color, theme.INK, theme.RAISED)
        if key == self._sync_key:
            return
        self._sync_key = key
        tag = self.sync_tag
        if not text:
            tag.hide()
            return
        tag.setText(text)
        tag.setStyleSheet(f"color:{color}; background:{theme.RAISED}; border:1px solid {color};"
                          f" border-radius:9px; padding:1px 8px;")
        tag.show()

    def retranslate(self):
        """Language switched: re-make the texts that are built at run time."""
        self._density = None
        self._apply_density()
        self._refresh_texts()
        self.set_loop_info(None, self._loop_active)
        self.beatjump_label.setText(tr("{n} beats", n=4))
        self.badge.setToolTip(tr("Drag onto a playlist to add this track.") if self._title else "")
        self.heading.set_hint(tr("Drag onto a playlist to add this track.") if self._title else "")

    def deck_drag_info(self):
        """(deck id, letter, title, accent) for a drag of the loaded track, or None."""
        if not self.drag_deck_id or not self._title or self.remote:
            return None
        return self.drag_deck_id, self.deck_letter, self._title, self.accent_color

    # ---- drag-and-drop (library row -> this deck) -----------------------------------------------------
    def dragEnterEvent(self, event):  # noqa: N802 - Qt override
        if event.mimeData().hasFormat(TRACK_MIME_TYPE):
            event.acceptProposedAction()

    def dropEvent(self, event):  # noqa: N802 - Qt override
        data = event.mimeData().data(TRACK_MIME_TYPE)
        rows = decode_track_rows(data) if data else []
        if rows:
            self.track_row_dropped.emit(rows[0])      # the row the drag started from
            event.acceptProposedAction()

    # ---- internal handlers -----------------------------------------------------
    def _on_pad_mode_clicked(self, key: str):
        self._pad_mode = key
        for pad in self.pad_buttons:
            pad.editable = key == "hotcue"
            pad.update()
        self.mode_segment.set_current(key)
        self.pad_mode_clicked.emit(key)

    def _on_pad_released(self, index: int):
        if self._pad_mode == "hotcue":
            self.hotcue_released.emit(index + 1)

    def _on_pad_clicked(self, index: int):
        if self._pad_mode == "hotcue":
            self.hotcue_clicked.emit(index + 1)
        elif self._pad_mode == "loop":
            self._loop_beats = float(self.LOOP_PRESETS[index])
            self.loop_pad_clicked.emit(self.LOOP_PRESETS[index])
        elif self._pad_mode == "beatjump":
            self.beatjump_pad_clicked.emit(self.BEATJUMP_PRESETS[index])

    # ---- state refresh -----------------------------------------------------
    def refresh_motion(self, state: DeckState, position_sec: float | None = None):
        """Per-frame part (jog ring/platter) - driven by the ~60 fps timer (the window may
        call it on alternate frames for the platters when four decks are showing)."""
        pos = state.position_sec if position_sec is None else position_sec
        playing = state.playing
        warning = 0 < state.remaining_sec < 30 and playing
        progress = pos / state.duration_sec if state.duration_sec else 0.0
        cue_fracs = []
        if state.duration_sec:
            for cue in state.hot_cues.values():
                cue_fracs.append((cue.position_sec / state.duration_sec, cue.color))
        tempo_factor = 1.0 + state.tempo_percent * state.pitch_range
        self.jog_wheel.set_state(progress, playing, warning, cue_fracs, pos, tempo_factor)

    def refresh(self, state: DeckState, beat_fractions: list[float] | None = None, motion: bool = True):
        if not state.loaded and not self._title:
            self.bpm_label.setText("--")
        else:
            self.bpm_label.setText(f"{state.effective_bpm:.2f}" if state.effective_bpm else "--")
        pct = state.tempo_percent * state.pitch_range * 100
        sign = "+" if pct > 0.049 else ("−" if pct < -0.049 else "±")
        rng = tr("WIDE") if state.pitch_range >= 0.5 else f"±{int(round(state.pitch_range * 100))}"
        self.tempo_line_label.setText(f"{sign}{abs(pct):.1f}% · {rng}")
        self.remain_label.setText(f"−{format_time(state.remaining_sec)}")
        elapsed = format_time(state.position_sec)
        self.elapsed_label.setText(tr("Elapsed {t}", t=elapsed) if self.variant == "row" else elapsed)

        playing = state.playing
        self.play_button.setText("PAUSE" if playing else "PLAY")
        self.play_button.set_active(playing)

        self.sync_toggle.set_active(state.synced)
        self._refresh_sync_tag(state)
        if self.grid_toggle.isChecked() != state.grid_edit:
            self.grid_toggle.blockSignals(True)
            self.grid_toggle.setChecked(state.grid_edit)
            self.grid_toggle.blockSignals(False)
            self.grid_toggle.update()
            self._apply_grid_mode()
        if state.grid_edit:
            self.grid_bar.set_state(state.bpm, state.grid_offset_ms, state.grid_edited, state.grid_can_undo,
                                    state.loaded and state.bpm > 0)
        for toggle, on in ((self.keylock_toggle, state.keylock), (self.quantize_toggle, state.quantize)):
            if toggle.isChecked() != on:   # setChecked + repaint only on a real change (10 Hz tick)
                toggle.blockSignals(True)
                toggle.setChecked(on)
                toggle.blockSignals(False)
                toggle.update()

        current = next((k for k in self.range_segment.buttons if abs(float(k) - state.pitch_range) < 1e-6), None)
        if current != self.range_segment.current():
            self.range_segment.set_current(current)

        if not self.tempo_slider._drag:
            self.tempo_slider.setValue(0.5 - state.tempo_percent / 2.0)

        if state.loop_active != self._loop_active:
            self.set_loop_info(None, state.loop_active)

        scheme, dark = pad_colors.current(), theme.current_name() == "dark"
        for i, pad in enumerate(self.pad_buttons):
            if self._pad_mode == "hotcue":
                cue = state.hot_cues.get(i + 1)
                if cue:
                    # per-cue mode shows the cue's own colour (in the current palette), else the hot cue colour
                    color = scheme.hotcue_color(theme.cue_color(cue.color or theme.CUE_COLORS[i]), dark)
                    pad.set_content(str(i + 1), cue.name or tr("Cue {n}", n=i + 1), None, True,
                                    color=color, tone="solid")
                else:
                    pad.set_content(str(i + 1), "—", None, False)
            elif self._pad_mode == "loop":
                beats = self.LOOP_PRESETS[i]
                active = self._loop_active and abs(beats - self._loop_beats) < 1e-6
                pad.set_content(tr("beats"), _beats_text(beats), None, True, selected=active, loop_on=True,
                                color=scheme.color(pad_colors.MODE_LOOP, dark), tone="solid" if active else "tint")
            else:
                pad.set_content(tr("jump"), f"{self.BEATJUMP_PRESETS[i]:+d}", None, True,
                                color=scheme.color(pad_colors.MODE_BEATJUMP, dark), tone="tint")

        if motion:
            self.refresh_motion(state)
