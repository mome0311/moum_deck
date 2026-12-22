"""Mixer, v4 (`MixerV4.dc.html`), channel strips in the "EQ first" form: GAIN and FILTER small on top,
HI / MID / LOW large below them with the meter and a ticked channel fader beside, every knob named
above it and ringed in its band's colour, CUE at the bottom; MASTER column with L/R meters, master
knob, LIMITER pill, output name and one PHONES block per controller; crossfader with a
Smooth / Linear / Sharp curve segment (F-02, F-03, F-04, F-12, F-13, F-17)."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from . import theme
from .i18n import tip, tr
from .knob import Knob
from .widgets import Badge, Dot, Fader, Meter, Pill, Segment, dispose, hbox, label, small_label


class ChannelStripWidget(QWidget):
    gain_changed = Signal(float)     # 0..1 -> caller maps to actual gain range
    eq_high_changed = Signal(float)  # -1..1
    eq_mid_changed = Signal(float)
    eq_low_changed = Signal(float)
    filter_changed = Signal(float)
    volume_changed = Signal(float)   # 0..1
    pfl_toggled = Signal(bool)
    xf_assign_changed = Signal(str)  # "thru" | "A" | "B" (partner channels only: our decks' come from the hardware)

    XF_STATES = ("thru", "A", "B")

    def __init__(self, deck_letter: str, accent_color: str | None = None, parent=None, remote: bool = False):
        super().__init__(parent)
        self.remote = remote
        self.badge = Badge(deck_letter, accent_color or theme.GROOVE, 26)
        self.letter_label = self.badge
        self.gain_readout = label(tr("AUTO ±0.0 dB"), 10, 600, theme.MUTE)

        self.gain_knob = Knob(0.5, ring_color=theme.INK)
        self.high_knob = Knob(0.5, ring_color=theme.EQ_HI)
        self.mid_knob = Knob(0.5, ring_color=theme.EQ_MID)
        self.low_knob = Knob(0.5, ring_color=theme.EQ_LOW)
        self.filter_knob = Knob(0.5, ring_color=theme.EQ_FILTER)
        self.gain_knob.valueChanged.connect(self.gain_changed)
        self.high_knob.valueChanged.connect(lambda v: self.eq_high_changed.emit(v * 2 - 1))
        self.mid_knob.valueChanged.connect(lambda v: self.eq_mid_changed.emit(v * 2 - 1))
        self.low_knob.valueChanged.connect(lambda v: self.eq_low_changed.emit(v * 2 - 1))
        self.filter_knob.valueChanged.connect(lambda v: self.filter_changed.emit(v * 2 - 1))

        self.pfl_button = Pill("CUE", height=26, px=11, checkable=True)
        self.pfl_button.toggled.connect(self.pfl_toggled)
        self.xf_button: Pill | None = None
        self._xf_state = "thru"
        if remote:                                     # the crossfader side of a partner channel is chosen here
            self.xf_button = Pill("XF –", height=26, px=11)
            self.xf_button.clicked.connect(self._cycle_xf)
            tip(self.xf_button, tr("Crossfader: not assigned (–), A side or B side. Click to change."))

        self.meter = Meter(6)
        self.volume = Fader(Qt.Vertical, 0.8, groove_w=12, cap=(32, 16), ticks=True)
        self.volume.valueChanged.connect(self.volume_changed)

        self.knob_labels = [label(text, 10, 700, color)
                            for text, color in ((tr("GAIN"), theme.INK), (tr("HI"), theme.EQ_HI), (tr("MID"), theme.EQ_MID),
                                                (tr("LOW"), theme.EQ_LOW), (tr("FILTER"), theme.EQ_FILTER))]
        self.knobs = [self.gain_knob, self.high_knob, self.mid_knob, self.low_knob, self.filter_knob]
        self._stash = QWidget(self)
        self._stash.hide()
        self._body: QWidget | None = None
        self._compact = False
        self._tight = False
        self._stack_level: int | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._compact = None            # so set_compact(False) below builds the first body
        self.set_compact(False)

    def _cycle_xf(self):
        self.set_xf_assign(self.XF_STATES[(self.XF_STATES.index(self._xf_state) + 1) % 3])
        self.xf_assign_changed.emit(self._xf_state)

    def set_xf_assign(self, state: str):
        if self.xf_button is None or state not in self.XF_STATES:
            return
        self._xf_state = state
        self.xf_button.setText("XF –" if state == "thru" else f"XF {state}")
        self.xf_button.set_active(state != "thru")

    def set_tight(self, tight: bool):
        """Short mixer (4 decks on 1366x768 screens): closer rows, so the channel fader keeps its travel."""
        if self._tight != tight:
            self._tight = tight
            if self._body is not None:
                lay = self._body.layout()
                lay.setSpacing(3 if tight else 6)
                pad = 4
                lay.setContentsMargins(pad, 3 if tight else 6, pad, 3 if tight else 6)
            self._stack_level = None
            self._apply_stack_level()

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.PAPER))
        p.drawRoundedRect(QRectF(self.rect()), 14, 14)
        p.end()

    def set_compact(self, compact: bool):
        """Both sizes share one layout: the channel letter on top; GAIN and FILTER small in a row of
        their own; HI / MID / LOW (what a DJ reaches for every track) large in a column with the
        meter and the channel fader beside it; CUE at the bottom. Every knob's name sits above it.
        `compact` (4 decks) only changes the sizes."""
        if compact == self._compact and self._body is not None:
            return
        self._compact = compact
        self.volume.cap = self.FADER_CAP_COMPACT if compact else self.FADER_CAP_WIDE
        self.volume.groove_w = 10 if compact else 12
        self.meter.setFixedWidth(5 if compact else 6)
        self.volume.setMinimumSize(self.volume.cap[0] + 2, 60)
        for w in [self.badge, self.gain_readout, *self.knob_labels, *self.knobs, self.pfl_button,
                  self.meter, self.volume, *([self.xf_button] if self.xf_button else [])]:
            w.setParent(self._stash)
        body = QWidget(self)
        lay = QVBoxLayout(body)
        pad = 4
        lay.setContentsMargins(pad, 6, pad, 6)
        lay.setSpacing(3 if self._tight else 6)
        lay.setAlignment(Qt.AlignTop)
        self.gain_readout.setFont(theme.font(9, 600))
        self.gain_readout.setAlignment(Qt.AlignHCenter)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addStretch(1)
        top.addWidget(self.badge)
        top.addStretch(1)
        lay.addLayout(top)
        lay.addWidget(self.gain_readout)

        def cell(i: int) -> QVBoxLayout:
            c = QVBoxLayout()
            c.setSpacing(2)
            c.setContentsMargins(0, 0, 0, 0)
            c.addWidget(self.knob_labels[i], 0, Qt.AlignHCenter)
            c.addWidget(self.knobs[i], 0, Qt.AlignHCenter)
            return c

        gain_i, hi_i, mid_i, low_i, filt_i = range(5)
        trim = QHBoxLayout()
        trim.setContentsMargins(0, 0, 0, 2)
        trim.setSpacing(2)
        trim.addLayout(cell(gain_i), 1)
        trim.addLayout(cell(filt_i), 1)
        lay.addLayout(trim)
        rule = QFrame()
        rule.setFixedHeight(1)
        rule.setStyleSheet(f"background:{theme.RAISED}; border:none;")
        lay.addWidget(rule)
        middle = QHBoxLayout()
        middle.setSpacing(3 if compact else 4)
        eq = QVBoxLayout()
        eq.setSpacing(0)
        for n, i in enumerate((hi_i, mid_i, low_i)):
            if n:
                eq.addStretch(1)
            eq.addLayout(cell(i))
        middle.addLayout(eq)
        middle.addWidget(self.meter)
        middle.addWidget(self.volume)
        lay.addLayout(middle, 1)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(4)
        bottom.addWidget(self.pfl_button, 1)
        if self.xf_button is not None:
            bottom.addWidget(self.xf_button, 1)
        lay.addLayout(bottom)
        self._badge_top, self._badge_bottom, self._stack_lay = top, bottom, lay
        if self._body is not None:
            self.layout().removeWidget(self._body)
            dispose(self._body)
        self.layout().addWidget(body)
        body.show()
        self._body = body
        self._stack_level = None
        self._apply_stack_level()

    # Sizes by how much height the strip has: (HI/MID/LOW knob, GAIN/FILTER knob, name px, AUTO read-out,
    # names shown, deck letter on top). The first one whose layout fits is used.
    LEVELS_WIDE = ((42, 32, 11, True, True, True), (42, 32, 11, False, True, True), (38, 28, 10, False, True, True),
                   (36, 26, 10, False, True, False), (32, 24, 9, False, True, False), (28, 22, 9, False, True, False),
                   (28, 22, 9, False, False, False))
    LEVELS_COMPACT = ((34, 28, 10, False, True, True), (30, 24, 9, False, True, True),
                      (28, 22, 9, False, True, False), (24, 20, 9, False, False, False))
    FADER_CAP_WIDE, FADER_CAP_COMPACT = (24, 16), (18, 16)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._apply_stack_level()

    def _apply_stack_level(self):
        if self._body is None:
            return
        levels = self.LEVELS_COMPACT if self._compact else self.LEVELS_WIDE
        lay = self._body.layout()
        chosen = len(levels) - 1
        for i, level in enumerate(levels):
            self._set_level(level)
            lay.invalidate()
            lay.activate()
            if lay.minimumSize().height() <= self.height() or self.height() <= 0:
                chosen = i
                break
        else:
            self._set_level(levels[-1])
        if chosen != self._stack_level:
            self._stack_level = chosen
            self.updateGeometry()

    def _set_level(self, level):
        eq, trim, px, readout, names, letter_top = level
        for i, k in enumerate(self.knobs):
            k.setFixedSize(*(((eq if i in (1, 2, 3) else trim),) * 2))
        for lbl in self.knob_labels:
            lbl.setFont(theme.font(px, 700))
            lbl.setVisible(names)
        self.gain_readout.setVisible(readout and not self._compact)
        if letter_top:
            if self._badge_bottom.indexOf(self.badge) >= 0:
                self._badge_bottom.removeWidget(self.badge)
                self._badge_top.insertWidget(1, self.badge)
        elif self._badge_top.indexOf(self.badge) >= 0:
            self._badge_top.removeWidget(self.badge)
            self._badge_bottom.insertWidget(0, self.badge)

    def knob_names_shown(self) -> bool:
        return all(not lbl.isHidden() for lbl in self.knob_labels)

    def set_meter_db(self, db: float):
        self.meter.set_db(db)

    def set_gain_readout(self, db: float):
        sign = "+" if db > 0.05 else ("−" if db < -0.05 else "±")
        self.gain_readout.setText(tr("AUTO {sign}{db} dB", sign=sign, db=f"{abs(db):.1f}"))


class HeadphoneBusWidget(QWidget):
    volume_changed = Signal(float)
    mix_changed = Signal(float)

    def __init__(self, controller_label: str, accent_color: str | None = None, parent=None):
        super().__init__(parent)
        self.dot = Dot(accent_color or theme.GROOVE, 8)
        self.name_label = label(controller_label, 12, 700)
        self.mix_knob = Knob(0.5)
        self.volume_knob = Knob(0.8)
        self.mix_knob.valueChanged.connect(self.mix_changed)
        self.volume_knob.valueChanged.connect(self.volume_changed)

        knobs = QHBoxLayout()
        knobs.setSpacing(14)
        self.knob_captions: list[QWidget] = []
        for text, knob in ((tr("CUE/MST"), self.mix_knob), (tr("VOL"), self.volume_knob)):
            col = QVBoxLayout()
            col.setSpacing(3)
            col.addWidget(knob, 0, Qt.AlignHCenter)
            cap = label(text, 9, 700, theme.MUTE)
            self.knob_captions.append(cap)
            col.addWidget(cap, 0, Qt.AlignHCenter)
            tip(knob, text)
            knobs.addLayout(col)
        knobs.addStretch(1)
        self.mini_dot = Dot(accent_color or theme.GROOVE, 8)     # stands in for the name row when compact
        self.mini_dot.setVisible(False)
        knobs.insertWidget(0, self.mini_dot, 0, Qt.AlignVCenter)
        self.name_row = QWidget()
        self.name_row.setLayout(hbox(self.dot, self.name_label, None, spacing=6))
        self.name_row.layout().setContentsMargins(0, 0, 0, 0)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(self.name_row)
        lay.addLayout(knobs)

    def set_compact(self, compact: bool):
        """Short mixer: the name row folds into the knob row (a dot) and the captions under the
        knobs go; the name stays as a tool tip."""
        for cap in self.knob_captions:
            cap.setVisible(not compact)
        self.name_row.setVisible(not compact)
        self.mini_dot.setVisible(compact)
        tip(self, self.name_label.text() if compact else "")

    def sync_from_bus(self, bus):
        if bus is not None:
            self.volume_knob.sync_value(bus.volume)
            self.mix_knob.sync_value(bus.mix)

    def set_identity(self, name: str, color: str):
        self.name_label.setText(name)
        self.dot.set_color(color)
        self.mini_dot.set_color(color)


class MixerWidget(QWidget):
    crossfader_changed = Signal(float)
    crossfader_curve_changed = Signal(str)  # "smooth" | "linear" | "sharp"
    master_volume_changed = Signal(float)
    limiter_toggled = Signal(bool)
    fx_toggled = Signal(int)          # effect index 0-3

    def __init__(self, deck_letters: list[str], accent_colors: dict[str, str] | None = None, parent=None):
        super().__init__(parent)
        accent_colors = accent_colors or {}
        self.channel_strips: dict[str, ChannelStripWidget] = {}
        self.headphone_buses: dict[str, HeadphoneBusWidget] = {}
        for letter in deck_letters:
            self.channel_strips[letter] = ChannelStripWidget(letter, accent_colors.get(letter, theme.GROOVE))

        # ---- master column -----------------------------------------------------
        self.master_meter_l = Meter(6)
        self.master_meter_r = Meter(6)
        for m in (self.master_meter_l, self.master_meter_r):
            m.setFixedHeight(110)
        self.master_knob = Knob(0.85, size=34)
        self.limiter_knob = self.master_knob   # legacy name
        self.master_knob.valueChanged.connect(self.master_volume_changed)
        self.limiter_button = Pill(tr("LIMITER"), height=22, px=10, checkable=True)
        self.limiter_button.setChecked(True)
        self.limiter_button.toggled.connect(self.limiter_toggled)
        self.master_out_label = label(tr("Out · {owner}", owner="-"), 11, 600, theme.MUTE)

        master = QVBoxLayout()
        master.setSpacing(8)
        master.addWidget(small_label(tr("MASTER")))
        knob_col = QVBoxLayout()
        knob_col.setSpacing(8)
        knob_col.addWidget(self.master_knob, 0, Qt.AlignHCenter)
        knob_col.addStretch(1)
        knob_col.addWidget(self.limiter_button, 0, Qt.AlignHCenter)
        meters = QHBoxLayout()
        meters.setSpacing(4)
        meters.addWidget(self.master_meter_l)
        meters.addWidget(self.master_meter_r)
        meters.addSpacing(10)
        meters.addLayout(knob_col)
        meters.addStretch(1)
        master.addLayout(meters)
        master.addWidget(self.master_out_label)
        master.addSpacing(4)
        # FX select (the same four master effects as the controller's FX 1-4)
        master.addWidget(small_label(tr("FX")))
        fx_grid = QGridLayout()
        fx_grid.setSpacing(4)
        self.fx_buttons: list[Pill] = []
        for i, name in enumerate([tr("Echo"), tr("Reverb"), tr("Flanger"), tr("Crush")]):
            b = Pill(name, height=22, px=10, pad=6)
            b.clicked.connect(lambda _c=False, n=i: self.fx_toggled.emit(n))
            tip(b, tr("Arm {name}. Then turn a channel's FILTER knob away from the centre "
                      "to bring the effect in on that channel.", name=name))
            self.fx_buttons.append(b)
            fx_grid.addWidget(b, i // 2, i % 2)
        master.addLayout(fx_grid)
        master.addWidget(small_label(tr("PHONES")))
        self.headphones_layout = QVBoxLayout()
        self.headphones_layout.setSpacing(10)
        master.addLayout(self.headphones_layout)
        master.addStretch(1)
        self.master_col = QWidget()
        self.master_col.setLayout(master)

        # ---- crossfader row -----------------------------------------------------
        self.crossfader = Fader(Qt.Horizontal, 0.5, groove_w=12, cap=(18, 32), center_line=True)
        self.crossfader.valueChanged.connect(lambda v: self.crossfader_changed.emit(v * 2 - 1))
        self.xf_left_label = label("A", 12, 800)
        self.xf_right_label = label("B", 12, 800)
        self.curve_segment = Segment([("smooth", tr("Smooth")), ("linear", tr("Linear")), ("sharp", tr("Sharp"))],
                                     current="smooth", groove=theme.RAISED, item_height=22, px=11, pad=3, item_pad=9)
        self.curve_segment.changed.connect(self.crossfader_curve_changed)
        self.curve_buttons = self.curve_segment.buttons

        self._grid = QGridLayout()
        self._grid.setHorizontalSpacing(14)
        self._grid.setVerticalSpacing(0)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(14)
        self._outer = lay
        self._tight = False
        lay.addLayout(self._grid, 1)
        lay.addLayout(hbox(self.xf_left_label, self.crossfader, self.xf_right_label, 8, self.curve_segment, spacing=10))
        self._order: list[str] = []
        self._local_order: list[str] = []
        self._master_width: int | None = None
        self.remote_keys: list[str] = []         # the partner's channels shown after ours ("P1".."P4")
        self.set_channel_order([l for l in deck_letters if l in ("A", "B")] or deck_letters)

    # width one extra partner strip takes (the partner's decks take the places of C and D and need none)
    REMOTE_STRIP_W = 76

    def _remote_placed(self) -> dict[str, str]:
        """The partner's strips that stand in for C and D, by the local letter they replace."""
        return {local: key for local, key in (("C", "P1"), ("D", "P2")) if key in self.remote_keys}

    def remote_extra_width(self) -> int:
        placed = set(self._remote_placed().values())
        return self.REMOTE_STRIP_W * len([k for k in self.remote_keys if k not in placed])

    def set_remote_strips(self, channels: dict[str, tuple[str, str]], accent: str | None = None):
        """The partner's channels to show, {key: (badge text, tooltip)}: P1 and P2 replace our C and D, any other
        (an older partner's master, "P0") sits to the right of the decks."""
        for key, (text, hint) in channels.items():
            strip = self.channel_strips.get(key)
            if strip is None:
                strip = ChannelStripWidget(text, accent or theme.S2, remote=True)
                self.channel_strips[key] = strip
            strip.badge.letter = text
            strip.badge.update()
            tip(strip, hint)
        for key in [k for k in self.channel_strips if k.startswith("P") and k not in channels]:
            self.channel_strips[key].setVisible(False)
        self.remote_keys = list(channels)
        self.set_channel_order(self._local_order, self._master_width)

    def set_channel_order(self, letters: list[str], master_width: int | None = None):
        """Which strips are shown, left to right (4 decks: C, A, B, D - the partner's decks stand in for C and D
        while it is connected), plus the master column width (README: 1a-2 150px, 1a-4 130px, 1b-2 130px,
        1b-4 110px)."""
        self._local_order, self._master_width = list(letters), master_width
        placed = self._remote_placed()
        letters = [placed.get(l, l) for l in letters]
        letters += [k for k in self.remote_keys if k not in letters]
        while self._grid.count():
            self._grid.takeAt(0)
        for strip in self.channel_strips.values():
            strip.setVisible(False)
        compact = len(letters) > 2
        for i, letter in enumerate(letters):
            strip = self.channel_strips[letter]
            strip.set_compact(compact)
            strip.setVisible(True)
            self._grid.addWidget(strip, 0, i)
            self._grid.setColumnStretch(i, 1)
        for i in range(len(letters), 5):
            self._grid.setColumnStretch(i, 0)
        self._grid.addWidget(self.master_col, 0, len(letters))
        self.master_col.setFixedWidth(master_width or (130 if compact else 150))
        self._order = letters
        self._tight = None       # re-evaluated (and re-applied to the strips) on the next resize
        if self.height() > 0:
            self._apply_tight()

    METER_HEIGHTS = (110, 90, 72, 66, 56, 48)
    TIGHT_BELOW = 330        # mixer height (1366x768 screens): smaller margins and gaps
    TIGHT_BELOW_4 = 380      # the same with four channel strips

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._apply_tight()
        self._fit_master_column()

    def _apply_tight(self):
        tight = self.height() < (self.TIGHT_BELOW if len(self._order) <= 2 else self.TIGHT_BELOW_4)
        if tight != self._tight:
            self._tight = tight
            m = 12 if tight else 20
            self._outer.setContentsMargins(m, m, m, m)
            self._outer.setSpacing(8 if tight else 14)
            for strip in self.channel_strips.values():
                strip.set_tight(tight)

    def _fit_master_column(self):
        """Short mixer (laptop screens): the master meters give height back so the PHONES knobs
        are not cut off at the bottom."""
        m = self._outer.contentsMargins()
        avail = self.height() - m.top() - m.bottom() - self._outer.spacing() - 34   # crossfader row
        lay = self.master_col.layout()
        chosen = self.METER_HEIGHTS[-1]
        for bus in self.headphone_buses.values():
            bus.set_compact(False)
        for h in self.METER_HEIGHTS:
            for m in (self.master_meter_l, self.master_meter_r):
                m.setFixedHeight(h)
            lay.invalidate()
            if lay.minimumSize().height() <= avail:
                chosen = h
                break
        for m in (self.master_meter_l, self.master_meter_r):
            m.setFixedHeight(chosen)
        lay.invalidate()
        tight = lay.minimumSize().height() > avail
        for bus in self.headphone_buses.values():
            bus.set_compact(tight)
        self.master_out_label.setVisible(True)
        lay.invalidate()
        if tight and lay.minimumSize().height() > avail:
            self.master_out_label.setVisible(False)        # last resort: the "Out ·" caption

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.TILE))
        p.drawRoundedRect(QRectF(self.rect()), 24, 24)
        p.end()

    def set_deck_letters(self, left: str, right: str):
        self.xf_left_label.setText(left)
        self.xf_right_label.setText(right)

    def add_headphone_bus(self, controller_label: str, accent_color: str | None = None) -> HeadphoneBusWidget:
        widget = HeadphoneBusWidget(controller_label, accent_color)
        self.headphone_buses[controller_label] = widget
        self.headphones_layout.addWidget(widget)
        self._fit_master_column()
        return widget

    def sync_from_engine(self, mixer, deck_letters: dict[str, str], cue_bus_for_deck, xfader_pair: str | None):
        """Mirror the audio engine onto the on-screen controls, so moving a knob or
        fader on the controller moves it here too. Never emits the widgets' change
        signals and never overrides a control the mouse is currently dragging."""
        deck_letters = {**deck_letters, **{rid: rid for rid in mixer.remote_channels}}
        for deck_id, letter in deck_letters.items():
            strip = self.channel_strips.get(letter)
            if strip is None or not strip.isVisible():
                continue
            channel = mixer.channels.get(deck_id) or mixer.remote_channels.get(deck_id)
            if channel is None:
                continue
            deck = channel.deck
            if strip.remote:
                strip.set_xf_assign({"thru": "thru", "A": "A", "B": "B"}[channel.xfader_assign.value])
            strip.gain_knob.sync_value(deck.trim_gain / 2.0)
            strip.high_knob.sync_value((deck.eq.high_gain + 1) / 2)
            strip.mid_knob.sync_value((deck.eq.mid_gain + 1) / 2)
            strip.low_knob.sync_value((deck.eq.low_gain + 1) / 2)
            strip.filter_knob.sync_value((deck.filter.position + 1) / 2)
            strip.volume.sync_value(channel.volume)
            cued = cue_bus_for_deck(deck_id) in channel.cue_controllers
            if strip.pfl_button.isChecked() != cued:
                strip.pfl_button.blockSignals(True)
                strip.pfl_button.setChecked(cued)
                strip.pfl_button.blockSignals(False)
                strip.pfl_button.update()
        if xfader_pair is not None:
            self.crossfader.sync_value((mixer.crossfader_positions.get(xfader_pair, 0.0) + 1) / 2)
        self.master_knob.sync_value(mixer.master_gain)
        for b, on in zip(self.fx_buttons, mixer.fx.enabled):
            b.set_active(on)
        if self.limiter_button.isChecked() != mixer.limiter_enabled:
            self.limiter_button.blockSignals(True)
            self.limiter_button.setChecked(mixer.limiter_enabled)
            self.limiter_button.blockSignals(False)
            self.limiter_button.update()

    def set_master_meter_db(self, db: float):
        self.master_meter_l.set_db(db)
        self.master_meter_r.set_db(db)
