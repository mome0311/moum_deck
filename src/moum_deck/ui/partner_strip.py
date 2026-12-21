"""A thin band under the header while a partner PC is connected: its name and the round-trip time. The partner's
decks themselves are decks 3 and 4 of this window (see MainWindow), so the band only says whose they are and warns
when both PCs hold the same piece, so the two DJs do not play the same record."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..partner.state import DeckState
from ..partner.view import LOCAL_FOR_PARTNER
from . import theme
from .i18n import tr

STRIP_H = 40
STRIP_H_SHORT = 32     # 1366x768 and the like


class PartnerStrip(QWidget):
    changed = Signal()      # the name, the round-trip time or the same-track warning changed

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(STRIP_H)
        self.short = False
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.name = ""
        self.rtt_ms: float | None = None
        self.decks: list[DeckState] = []
        self.mine: list[DeckState] = []
        self.audio_delay = 0.0           # seconds; set by the window while the partner's audio is in
        self.setVisible(False)

    def set_link(self, name: str | None, rtt_ms: float | None = None):
        """The partner's name (None = nobody connected: the band hides)."""
        self.name = name or ""
        self.rtt_ms = rtt_ms
        if not name:
            self.decks = []
        self._show()
        self.update()
        self.changed.emit()

    def set_short(self, short: bool):
        """A short window (1366x768): a thinner band."""
        if short != self.short:
            self.short = short
            self._show()
            self.changed.emit()

    def _show(self):
        """A short window (1366x700) has no height for a band: the header carries the name instead (chip_text)."""
        self.setVisible(bool(self.name) and not self.short)

    def chip_text(self) -> str:
        """The one-line form for the header on a short screen ('' = nothing to show or the band is shown)."""
        if not self.name or not self.short:
            return ""
        text = f"{tr('PARTNER')}  {self.name}"
        if self.rtt_ms is not None:
            text += f"  {self.rtt_ms:.0f} ms"
        same = self.duplicates()
        if same:
            text += "  ⚠ " + tr("SAME TRACK") + " " + ", ".join(f"{a}={b}" for a, b in same)
        return text

    def set_decks(self, decks: list[DeckState]):
        self.decks = list(decks)
        self.update()
        self.changed.emit()

    def set_mine(self, decks: list[DeckState]):
        """Our own decks, to spot a track both PCs hold."""
        self.mine = list(decks)
        self.changed.emit()

    def duplicates(self) -> list[tuple[str, str]]:
        """(our deck letter, the letter the partner's deck has here: C or D) of every piece both PCs hold."""
        return [(m.letter, theme.DECK_LETTERS.get(LOCAL_FOR_PARTNER.get(d.deck_id, ""), d.letter))
                for d in self.decks if d.deck_id in LOCAL_FOR_PARTNER for m in self.mine if d.same_track_as(m)]

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(24, 3, -24, -3)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.TILE))
        p.drawRoundedRect(r, 12, 12)
        x = r.left() + 16
        p.setPen(QColor(theme.MUTE))
        p.setFont(theme.font(11, 800))
        p.drawText(QRectF(x, r.top(), 70, r.height()), Qt.AlignLeft | Qt.AlignVCenter, tr("PARTNER"))
        x += 74
        p.setPen(QColor(theme.INK))
        p.setFont(theme.font(14, 700))
        name = QFontMetrics(theme.font(14, 700)).elidedText(self.name, Qt.ElideRight, 260)
        w = QFontMetrics(theme.font(14, 700)).horizontalAdvance(name)
        p.drawText(QRectF(x, r.top(), w + 4, r.height()), Qt.AlignLeft | Qt.AlignVCenter, name)
        x += w + 16
        p.setPen(QColor(theme.SOFT))
        p.setFont(theme.font(11, 600))
        if self.rtt_ms is not None:
            text = f"{self.rtt_ms:.0f} ms"
            p.drawText(QRectF(x, r.top(), 70, r.height()), Qt.AlignLeft | Qt.AlignVCenter, text)
            x += 70
        p.drawText(QRectF(x, r.top(), r.right() - x - 200, r.height()), Qt.AlignLeft | Qt.AlignVCenter,
                   tr("Decks C and D are the partner's"))
        same = self.duplicates()
        if same:
            p.setPen(QColor(theme.S2))
            p.setFont(theme.font(11, 800))
            text = tr("SAME TRACK") + " " + ", ".join(f"{a}={b}" for a, b in same)
            p.drawText(QRectF(r.right() - 220, r.top(), 204, r.height()), Qt.AlignRight | Qt.AlignVCenter, text)
