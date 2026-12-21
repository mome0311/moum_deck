"""The partner's decks, in a thin band under the header (shown only while a partner is connected).
One cell per partner deck: letter, title - artist, BPM / key and the time left. A deck holding the
same piece as one of ours is marked, so the two DJs do not play the same record."""
from __future__ import annotations

import time

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QMenu, QPushButton, QSizePolicy, QSlider, QWidget

from ..partner.state import (DeckState, PeerClock, beat_phase_now, effective_bpm, position_now,
                             track_key)
from . import theme
from .i18n import tr

STRIP_H = 76          # a lane with the partner's waveform under the text
STRIP_H_SHORT = 64    # 1366x768 and the like


def _mmss(sec: float) -> str:
    sec = int(max(0, sec))
    return f"{sec // 60}:{sec % 60:02d}"


class PartnerStrip(QWidget):
    remote_volume_changed = Signal(float)      # 0..1: the partner's audio in our mix
    remote_muted_changed = Signal(bool)
    remote_cue_changed = Signal(bool)
    sync_requested = Signal(str, float, float)  # our deck id, the partner deck's BPM, its place in the beat (0..1)

    REMOTE_W = 270                              # room the REMOTE controls take at the right while receiving

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(STRIP_H)
        self.short = False
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.name = ""
        self.rtt_ms: float | None = None
        self.decks: list[DeckState] = []
        self.mine: list[DeckState] = []
        self.receiving = False
        self.clock = PeerClock()
        self._sent_at = time.monotonic()                  # when (on our clock) the partner made its last state
        self.waves: dict[str, tuple[str, list[int]]] = {}    # partner deck id -> (track key, overview points)
        self._cells: list[tuple[QRectF, DeckState]] = []
        self._tick = QTimer(self)                         # the playheads move while a partner deck plays
        self._tick.setInterval(60)
        self._tick.timeout.connect(self._on_tick)
        self.volume = QSlider(Qt.Horizontal, self)
        self.volume.setRange(0, 100)
        self.volume.setValue(80)
        self.volume.setFixedWidth(110)
        self.mute = QPushButton("M", self)
        self.cue = QPushButton(tr("CUE"), self)
        for button, width in ((self.mute, 30), (self.cue, 44)):
            button.setCheckable(True)
            button.setFixedSize(width, 26)
            button.setCursor(Qt.PointingHandCursor)
        self.volume.valueChanged.connect(lambda v: self.remote_volume_changed.emit(v / 100.0))
        self.mute.toggled.connect(self.remote_muted_changed)
        self.cue.toggled.connect(self.remote_cue_changed)
        self._place_remote()
        self.setVisible(False)

    def set_receiving(self, on: bool):
        """The partner's audio is coming into our mix: show its level / mute / cue."""
        self.receiving = on
        self._place_remote()
        self.update()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._place_remote()

    def _place_remote(self):
        for w in (self.volume, self.mute, self.cue):
            w.setVisible(self.receiving)
        right = self.width() - 36
        y = (self.height() - 26) // 2
        self.cue.move(right - self.cue.width(), y)
        self.mute.move(self.cue.x() - 6 - self.mute.width(), y)
        self.volume.move(self.mute.x() - 10 - self.volume.width(), y)

    def set_link(self, name: str | None, rtt_ms: float | None = None):
        """The partner's name (None = nobody connected: the band hides)."""
        self.name = name or ""
        self.rtt_ms = rtt_ms
        if not name:
            self.clock.reset()
            self.waves.clear()
            self.decks = []
            self._tick.stop()
        elif rtt_ms is not None:
            self.clock.rtt_sec = max(0.0, rtt_ms) / 1000.0
        self.setVisible(bool(name))
        self.update()

    def set_short(self, short: bool):
        """A short window (1366x768): a thinner band."""
        if short != self.short:
            self.short = short
            self.setFixedHeight(STRIP_H_SHORT if short else STRIP_H)

    def set_decks(self, decks: list[DeckState], peer_time=None, arrived=None):
        """The partner's decks. `peer_time` (its clock when it made them) and `arrived` (ours) place its
        playheads and beats on our clock."""
        self.decks = list(decks)
        now = time.monotonic()
        if peer_time is not None and arrived is not None:
            self.clock.note(peer_time, arrived, self.rtt_ms)
            self._sent_at = self.clock.to_local(peer_time)
        else:
            self._sent_at = now
        if any(d.playing for d in self.decks) and self.isVisible():
            self._tick.start()
        self.update()

    def set_wave(self, deck_id: str, key: str, peaks: list[int]):
        self.waves[deck_id] = (key, list(peaks))
        self.update()

    def _on_tick(self):
        if not self.isVisible() or not any(d.playing for d in self.decks):
            self._tick.stop()
        self.update()

    def sync_target(self, d: DeckState) -> tuple[float, float] | None:
        """(BPM, place in the beat 0..1) of a partner deck right now, or None when it has no beat grid."""
        phase = beat_phase_now(d, self._sent_at, time.monotonic())
        bpm = effective_bpm(d)
        return (bpm, phase) if phase is not None and bpm > 0 else None

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() != Qt.LeftButton:
            return
        pos = event.position()
        for rect, d in self._cells:
            if rect.contains(pos) and d.loaded:
                self._sync_menu(d, event.globalPosition().toPoint())
                return

    def _sync_menu(self, d: DeckState, global_pos):
        """Click a partner deck: sync one of our decks to it."""
        menu = QMenu(self)
        title = menu.addAction(tr("Partner deck {letter}", letter=d.letter))
        title.setEnabled(False)
        menu.addSeparator()
        mine = [m for m in self.mine if m.loaded]
        if self.sync_target(d) is None:
            menu.addAction(tr("The partner's deck has no beat grid")).setEnabled(False)
        elif not mine:
            menu.addAction(tr("Load a track on one of your decks first")).setEnabled(False)
        for m in mine:
            act = menu.addAction(tr("Sync deck {letter} to this deck", letter=m.letter))
            act.setEnabled(self.sync_target(d) is not None and m.grid_bpm > 0)
            act.triggered.connect(lambda _c=False, did=m.deck_id, dd=d: self._emit_sync(did, dd))
        menu.exec(global_pos)

    def _emit_sync(self, local_deck_id: str, d: DeckState):
        target = self.sync_target(d)          # taken when chosen, not when the menu opened
        if target is not None:
            self.sync_requested.emit(local_deck_id, target[0], target[1])

    def set_mine(self, decks: list[DeckState]):
        """Our own decks, to spot a track both PCs hold."""
        self.mine = list(decks)

    def duplicate(self, deck: DeckState) -> bool:
        return any(deck.same_track_as(m) for m in self.mine)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(24, 4, -24, -4)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.TILE))
        p.drawRoundedRect(r, 14, 14)
        head_w = 190.0
        p.setPen(QColor(theme.MUTE))
        p.setFont(theme.font(11, 800))
        p.drawText(QRectF(r.left() + 16, r.top() + 6, head_w, 16), Qt.AlignLeft | Qt.AlignVCenter, tr("PARTNER"))
        p.setPen(QColor(theme.INK))
        p.setFont(theme.font(15, 700))
        name = QFontMetrics(theme.font(15, 700)).elidedText(self.name, Qt.ElideRight, int(head_w - 24))
        p.drawText(QRectF(r.left() + 16, r.top() + 22, head_w, 20), Qt.AlignLeft | Qt.AlignVCenter, name)
        if self.rtt_ms is not None:
            p.setPen(QColor(theme.SOFT))
            p.setFont(theme.font(11, 600))
            p.drawText(QRectF(r.left() + head_w - 52, r.top() + 6, 50, 16), Qt.AlignRight | Qt.AlignVCenter,
                       f"{self.rtt_ms:.0f} ms")
        if self.receiving:
            p.setPen(QColor(theme.S2))
            p.setFont(theme.font(11, 800))
            p.drawText(QRectF(self.volume.x() - 66, r.top(), 60, r.height()), Qt.AlignRight | Qt.AlignVCenter,
                       tr("REMOTE"))
        self._cells = []
        shown = [d for d in self.decks if d.loaded or d.playing]
        cells = shown or self.decks
        left = r.left() + head_w + 12
        reserve = self.REMOTE_W if self.receiving else 0
        if not cells:
            return
        gap = 10.0
        w = (r.right() - 12 - reserve - left - gap * (len(cells) - 1)) / len(cells)
        for i, d in enumerate(cells):
            self._cell(p, QRectF(left + i * (w + gap), r.top() + 5, w, r.height() - 10), d)

    def _cell(self, p: QPainter, rect: QRectF, d: DeckState):
        self._cells.append((rect, d))
        accent = QColor(theme.S2 if d.deck_id in ("1", "2") else theme.DDJ)
        p.setPen(Qt.NoPen)
        p.setBrush(accent if d.playing else QColor(theme.RAISED))
        chip = QRectF(rect.left(), rect.top() + 3, 26, rect.height() - 6)
        p.drawRoundedRect(chip, 8, 8)
        p.setPen(QColor(theme.ON_ACCENT if d.playing else theme.SOFT))
        p.setFont(theme.font(14, 800))
        p.drawText(chip, Qt.AlignCenter, d.letter or "?")
        x = chip.right() + 8
        tw = rect.right() - x
        if not d.loaded:
            p.setPen(QColor(theme.SOFT))
            p.setFont(theme.font(12, 600))
            p.drawText(QRectF(x, rect.top(), tw, rect.height()), Qt.AlignLeft | Qt.AlignVCenter, "—")
            return
        title = f"{d.title} - {d.artist}" if d.artist else d.title
        p.setPen(QColor(theme.INK))
        p.setFont(theme.font(13, 700))
        p.drawText(QRectF(x, rect.top(), tw, 17), Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(theme.font(13, 700)).elidedText(title, Qt.ElideRight, int(tw)))
        bits = [f"{d.bpm:.1f}" if d.bpm else "", d.key, _mmss(d.remaining) if d.playing else ""]
        p.setPen(QColor(theme.MUTE))
        p.setFont(theme.font(11, 600))
        p.drawText(QRectF(x, rect.top() + 17, tw - 74, 15), Qt.AlignLeft | Qt.AlignVCenter,
                   "  ".join(b for b in bits if b))
        tag = tr("SAME TRACK") if self.duplicate(d) else (tr("CUE") if d.cued else "")
        if tag:
            tag_rect = QRectF(rect.right() - 74, rect.top() + 17, 74, 15)
            p.setFont(theme.font(10, 800))
            p.setPen(QColor(theme.S2))
            p.drawText(tag_rect, Qt.AlignRight | Qt.AlignVCenter, tag)
        lane = QRectF(x, rect.top() + 34, tw, max(8.0, rect.bottom() - rect.top() - 34))
        self._lane(p, lane, d, accent)

    def _lane(self, p: QPainter, lane: QRectF, d: DeckState, accent: QColor):
        """The partner's track overview with its playhead and bar lines (a bare line while the overview is
        still on its way, or when the partner sent none)."""
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.RAISED))
        p.drawRoundedRect(lane, 4, 4)
        wave = self.waves.get(d.deck_id)
        if wave is None or wave[0] != track_key(d) or not d.duration:
            return
        peaks = wave[1]
        n = len(peaks)
        mid, half = lane.center().y(), lane.height() / 2 - 1.5
        px = max(1.0, lane.width() / n)
        p.setBrush(QColor(theme.SOFT))
        for i, v in enumerate(peaks):
            h = max(1.0, half * v / 255.0)
            p.drawRect(QRectF(lane.left() + i * lane.width() / n, mid - h, px, 2 * h))
        now = time.monotonic()
        if d.grid_bpm > 0:
            step = 4 * 60.0 / d.grid_bpm                    # a bar; 2, 4, 8 bars... when the bars are too close
            while step / d.duration * lane.width() < 6 and step < d.duration:
                step *= 2
            p.setPen(QPen(QColor(theme.MUTE), 1))
            t = d.grid_first
            while t < 0:
                t += step
            while t < d.duration:
                gx = lane.left() + t / d.duration * lane.width()
                p.drawLine(int(gx), int(lane.top() + 2), int(gx), int(lane.bottom() - 2))
                t += step
        pos = position_now(d, self._sent_at, now)
        hx = lane.left() + min(1.0, pos / d.duration) * lane.width()
        p.setPen(QPen(accent, 2))
        p.drawLine(int(hx), int(lane.top()), int(hx), int(lane.bottom()))
