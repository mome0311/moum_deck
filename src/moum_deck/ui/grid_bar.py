"""Grid-edit bar of a deck (shown while GRID is on): slide the beat grid by milliseconds,
set a bar line at the playhead, fine-tune / double / halve the BPM, undo, reset to the
analysed grid, re-analyse. Pure view: it only emits signals; the window wires them to the
deck (so the bar needs no deck or audio engine to be tested)."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from . import theme
from .i18n import tip, tr
from .widgets import Pill, hbox, label, small_label, dispose, set_label_color

SHIFT_STEPS_MS = (-10.0, -1.0, 1.0, 10.0)
BPM_STEP = 0.01
BPM_STEP_SHIFT = 0.1


def format_readout(bpm: float, offset_ms: float) -> str:
    """"128.00 BPM · +12 ms" (offset against the analysed grid)."""
    if bpm <= 0:
        return "-- BPM"
    off = 0 if abs(offset_ms) < 0.5 else int(round(offset_ms))
    return f"{bpm:.2f} BPM · {off:+d} ms" if off else f"{bpm:.2f} BPM · 0 ms"


class GridBar(QWidget):
    shift_ms = Signal(float)           # grid slide, milliseconds (negative = earlier)
    set_downbeat = Signal()
    bpm_step = Signal(float)           # signed BPM step (0.01, or 0.1 with Shift)
    scale_bpm = Signal(float)          # 2.0 / 0.5
    undo = Signal()
    reset = Signal()
    reanalyse = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._wide = None
        self._h, self._px = 22, 11
        self.shift_buttons: list[Pill] = []
        for ms, text in zip(SHIFT_STEPS_MS, ("◀◀", "◀", "▶", "▶▶")):
            b = Pill(text, variant="secondary")
            b.clicked.connect(lambda _=False, m=ms: self.shift_ms.emit(m))
            amount = f"{abs(ms):g}"
            tip(b, tr("Slide the beat grid {ms} ms earlier", ms=amount) if ms < 0
                else tr("Slide the beat grid {ms} ms later", ms=amount))
            self.shift_buttons.append(b)
        self.set_button = Pill("SET", variant="primary")
        self.set_button.clicked.connect(self.set_downbeat)
        tip(self.set_button, tr("Set a bar line (beat 1) exactly at the playhead, keeping the BPM"))
        self.bpm_caption = small_label("BPM")
        self.bpm_minus = Pill("−", variant="secondary")
        self.bpm_plus = Pill("+", variant="secondary")
        self.bpm_minus.clicked.connect(lambda: self.bpm_step.emit(-self._step()))
        self.bpm_plus.clicked.connect(lambda: self.bpm_step.emit(self._step()))
        tip(self.bpm_minus, tr("Lower the grid BPM by 0.01 (Shift: 0.1); the beat at the playhead stays put"))
        tip(self.bpm_plus, tr("Raise the grid BPM by 0.01 (Shift: 0.1); the beat at the playhead stays put"))
        self.double_button = Pill("×2", variant="secondary")
        self.half_button = Pill("÷2", variant="secondary")
        self.double_button.clicked.connect(lambda: self.scale_bpm.emit(2.0))
        self.half_button.clicked.connect(lambda: self.scale_bpm.emit(0.5))
        tip(self.double_button, tr("Double the grid BPM (the analyser found half the tempo)"))
        tip(self.half_button, tr("Halve the grid BPM (the analyser found double the tempo)"))
        self.undo_button = Pill("UNDO", variant="secondary")
        self.reset_button = Pill("RESET", variant="secondary")
        self.reanalyse_button = Pill("RE-ANALYSE", variant="secondary")
        self.undo_button.clicked.connect(self.undo)
        self.reset_button.clicked.connect(self.reset)
        self.reanalyse_button.clicked.connect(self.reanalyse)
        tip(self.undo_button, tr("Undo the last grid edit"))
        tip(self.reset_button, tr("Reset the grid to the one analysed for this track"))
        tip(self.reanalyse_button, tr("Analyse this track again and replace the grid with the result"))
        self.readout = label("-- BPM", 13, 800)
        self.pills = [*self.shift_buttons, self.set_button, self.bpm_minus, self.bpm_plus, self.double_button,
                      self.half_button, self.undo_button, self.reset_button, self.reanalyse_button]
        self._rows: list[QWidget] = []
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(5)
        self.set_metrics(22, 11, 8)
        self.set_wide(False)
        self.set_state(0.0, 0.0, False, False, False)

    @staticmethod
    def _step() -> float:
        return BPM_STEP_SHIFT if QApplication.keyboardModifiers() & Qt.ShiftModifier else BPM_STEP

    # ---- look -----------------------------------------------------
    def set_metrics(self, height: int, px: int, pad: int):
        self._h, self._px = height, px
        for p in self.pills:
            p.setFixedHeight(height)
            p._h = height
            p._font = theme.font(px, 700)
            p._pad = pad
            p.updateGeometry()
        self.readout.setFont(theme.font(px + 2, 800))

    def set_wide(self, wide: bool):
        """wide: two rows (a full-width slot); otherwise three narrow rows."""
        if wide == self._wide:
            return
        self._wide = wide
        for w in (*self.pills, self.readout, self.bpm_caption):
            w.setParent(self)
        for r in self._rows:
            dispose(r)
        self._rows = []
        shifts = [*self.shift_buttons, 6, self.set_button]
        bpm = [self.bpm_caption, self.bpm_minus, self.bpm_plus, 8, self.double_button, self.half_button, 8,
               self.undo_button, self.reset_button]
        if wide:
            rows = [hbox(*shifts, 12, self.readout, None, spacing=4),
                    hbox(*bpm, None, self.reanalyse_button, spacing=4)]
        else:
            rows = [hbox(self.readout, None, self.reanalyse_button, spacing=4),
                    hbox(*shifts, None, spacing=4), hbox(*bpm, None, spacing=4)]
        for lay in rows:
            row = QWidget(self)
            row.setLayout(lay)
            self._lay.addWidget(row)
            self._rows.append(row)
        for w in (*self.pills, self.readout, self.bpm_caption):
            w.show()

    # ---- state -----------------------------------------------------
    def set_state(self, bpm: float, offset_ms: float, edited: bool, can_undo: bool, has_grid: bool):
        self.readout.setText(format_readout(bpm, offset_ms))
        set_label_color(self.readout, theme.INK if edited else theme.MUTE)
        for p in (*self.shift_buttons, self.set_button, self.bpm_minus, self.bpm_plus, self.double_button,
                  self.half_button):
            p.setEnabled(has_grid)
        self.undo_button.setEnabled(can_undo)
        self.reset_button.setEnabled(edited)
        self.reanalyse_button.setEnabled(has_grid)
