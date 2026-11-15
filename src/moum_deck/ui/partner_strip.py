"""The partner's decks, in a thin band under the header (shown only while a partner is connected).
One cell per partner deck: letter, title - artist, BPM / key and the time left. A deck holding the
same piece as one of ours is marked, so the two DJs do not play the same record."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QPushButton, QSizePolicy, QSlider, QWidget

from ..partner.state import DeckState
from . import theme
from .i18n import tr

STRIP_H = 52


def _mmss(sec: float) -> str:
    sec = int(max(0, sec))
    return f"{sec // 60}:{sec % 60:02d}"


class PartnerStrip(QWidget):
    remote_volume_changed = Signal(float)      # 0..1: the partner's audio in our mix
    remote_muted_changed = Signal(bool)
    remote_cue_changed = Signal(bool)

    REMOTE_W = 270                              # room the REMOTE controls take at the right while receiving

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(STRIP_H)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.name = ""
        self.rtt_ms: float | None = None
        self.decks: list[DeckState] = []
        self.mine: list[DeckState] = []
        self.receiving = False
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
        self.setVisible(bool(name))
        self.update()

    def set_decks(self, decks: list[DeckState]):
        self.decks = list(decks)
        self.update()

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
        p.drawText(QRectF(x, rect.top(), tw, rect.height() / 2),
                   Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(theme.font(13, 700)).elidedText(title, Qt.ElideRight, int(tw)))
        bits = [f"{d.bpm:.1f}" if d.bpm else "", d.key, _mmss(d.remaining) if d.playing else ""]
        p.setPen(QColor(theme.MUTE))
        p.setFont(theme.font(11, 600))
        p.drawText(QRectF(x, rect.top() + rect.height() / 2, tw - 52, rect.height() / 2),
                   Qt.AlignLeft | Qt.AlignVCenter, "  ".join(b for b in bits if b))
        tag = tr("SAME TRACK") if self.duplicate(d) else (tr("CUE") if d.cued else "")
        if tag:
            p.setPen(QPen(QColor(theme.S2), 1.5))
            p.setBrush(Qt.NoBrush)
            tag_rect = QRectF(rect.right() - 74, rect.top() + rect.height() / 2 + 2, 74, rect.height() / 2 - 4)
            p.setFont(theme.font(10, 800))
            p.setPen(QColor(theme.S2))
            p.drawText(tag_rect, Qt.AlignRight | Qt.AlignVCenter, tag)
