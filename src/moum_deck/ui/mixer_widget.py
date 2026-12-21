"""Mixer, v4 (`MixerV4.dc.html`): per-channel GAIN/HI/MID/LOW/FILTER knobs (label left,
28px knob right), CUE pill, meter + channel fader; MASTER column with L/R meters, master
knob, LIMITER pill, output name and one PHONES block per controller; crossfader with a
Smooth / Linear / Sharp curve segment (F-02, F-03, F-04, F-12, F-13, F-17)."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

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

        self.gain_knob = Knob(0.5)
        self.high_knob = Knob(0.5)
        self.mid_knob = Knob(0.5)
        self.low_knob = Knob(0.5)
        self.filter_knob = Knob(0.5)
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
        self.volume = Fader(Qt.Vertical, 0.8, groove_w=12, cap=(32, 16))
        self.volume.valueChanged.connect(self.volume_changed)

        self.knob_labels = [label(text, 10, 700, theme.MUTE)
                            for text in (tr("GAIN"), tr("HI"), tr("MID"), tr("LOW"), tr("FILTER"))]
        self.knobs = [self.gain_knob, self.high_knob, self.mid_knob, self.low_knob, self.filter_knob]
        self._stash = QWidget(self)
        self._stash.hide()
        self._body: QWidget | None = None
        self._stacked: bool | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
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
        """Short mixer (4 decks on 1366x768 screens): closer knob rows, so the channel fader
        keeps its travel."""
        if self._body is not None and self._body.layout() is not None and not self._stacked:
            self._body.layout().setSpacing(3 if tight else 8)

    def set_compact(self, compact: bool):
        """2 decks: label *under* each knob, so a strip is only as wide as its knob and
        the whole mixer can be narrower (more room for the decks). 4 decks: label beside a
        smaller knob, so four strips fit the tile's height."""
        stacked = not compact
        size = 24 if compact else 26
        for k in self.knobs:
            k.setFixedSize(size, size)
        if stacked == self._stacked:
            return
        self._stacked = stacked
        for w in [self.badge, self.gain_readout, *self.knob_labels, *self.knobs, self.pfl_button,
                  self.meter, self.volume, *([self.xf_button] if self.xf_button else [])]:
            w.setParent(self._stash)
        body = QWidget(self)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 0, 0)
        if stacked:
            # Narrow strip: knobs (label under each) in one column, meter + channel fader
            # beside them at full column height, CUE pill across the bottom.
            lay.setSpacing(6)
            self.gain_readout.setFont(theme.font(9, 600))
            self.gain_readout.setAlignment(Qt.AlignHCenter)
            top = QHBoxLayout()
            top.setContentsMargins(0, 0, 0, 0)
            top.addStretch(1)
            top.addWidget(self.badge)
            top.addStretch(1)
            lay.addLayout(top)
            lay.addWidget(self.gain_readout)
            knobs_col = QVBoxLayout()
            knobs_col.setSpacing(4)
            self._cells = []
            for lbl, knob in zip(self.knob_labels, self.knobs):
                lbl.setFont(theme.font(9, 700))
                cell = QVBoxLayout()
                cell.setSpacing(1)
                cell.addWidget(knob, 0, Qt.AlignHCenter)
                cell.addWidget(lbl, 0, Qt.AlignHCenter)
                knobs_col.addLayout(cell)
                knobs_col.addStretch(1)
                self._cells.append(cell)
            self._knobs_col, self._badge_top, self._stack_lay = knobs_col, top, lay
            middle = QHBoxLayout()
            middle.setSpacing(8)
            middle.addStretch(1)
            middle.addLayout(knobs_col)
            middle.addWidget(self.meter)
            middle.addWidget(self.volume)
            middle.addStretch(1)
            lay.addLayout(middle, 1)
            bottom = QHBoxLayout()
            bottom.setContentsMargins(0, 0, 0, 0)
            bottom.setSpacing(4)
            bottom.addWidget(self.pfl_button, 1)
            if self.xf_button is not None:
                bottom.addWidget(self.xf_button, 1)
            self._badge_bottom = bottom
            lay.addLayout(bottom)
            if self._body is not None:
                self.layout().removeWidget(self._body)
                dispose(self._body)
            self.gain_readout.setVisible(True)
            self.layout().addWidget(body)
            body.show()
            self._body = body
            self._stack_level = None
            self._apply_stack_level()
            return
        else:
            lay.setSpacing(8)
            self.gain_readout.setFont(theme.font(10, 600))
            lay.addLayout(hbox(self.badge, self.gain_readout, None, spacing=8))
            for lbl, knob in zip(self.knob_labels, self.knobs):
                lbl.setFont(theme.font(10, 700))
                lay.addLayout(hbox(lbl, None, knob, spacing=4))
        self.gain_readout.setVisible(stacked)
        if self.xf_button is not None:
            lay.addLayout(hbox(self.pfl_button, self.xf_button, spacing=4))
        else:
            lay.addWidget(self.pfl_button)
        fader_row = QHBoxLayout()
        fader_row.setSpacing(8)
        fader_row.addStretch(1)
        fader_row.addWidget(self.meter)
        fader_row.addWidget(self.volume)
        fader_row.addStretch(1)
        lay.addLayout(fader_row, 1)
        if self._body is not None:
            self.layout().removeWidget(self._body)
            dispose(self._body)
        self.layout().addWidget(body)
        body.show()
        self._body = body

    # 2 decks (knob names under the knobs): at or above ROOMY the strip has its full-size look;
    # down to SHORT the names stay (smaller knobs and type, the deck letter moves beside CUE,
    # the AUTO gain read-out gives way); only below SHORT do the names drop out.
    STACK_ROOMY = 300
    STACK_SHORT = 196

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if self._stacked:
            self._apply_stack_level()

    def _apply_stack_level(self):
        h = self.height()   # this strip's own height (not the mixer's)
        level = "roomy" if h >= self.STACK_ROOMY else ("short" if h >= self.STACK_SHORT else "tiny")
        if level == self._stack_level:
            return
        self._stack_level = level
        roomy = level == "roomy"
        if roomy:
            if self._badge_bottom.indexOf(self.badge) >= 0:
                self._badge_bottom.removeWidget(self.badge)
                self._badge_top.insertWidget(1, self.badge)
        elif self._badge_top.indexOf(self.badge) >= 0:
            self._badge_top.removeWidget(self.badge)
            self._badge_bottom.insertWidget(0, self.badge)
        self.gain_readout.setVisible(roomy)
        self._stack_lay.setSpacing(6 if roomy else 4)
        self._knobs_col.setSpacing(4 if roomy else 0)
        size = 26 if roomy else 24
        for k in self.knobs:
            k.setFixedSize(size, size)
        for cell in self._cells:
            cell.setSpacing(1 if roomy else 0)
        for lbl in self.knob_labels:
            lbl.setFont(theme.font(9 if roomy else 8, 700))
            lbl.setVisible(level != "tiny")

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
