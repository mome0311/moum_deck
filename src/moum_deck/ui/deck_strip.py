"""Slim deck status strip shown on top of the library while the decks are hidden (library
view, DEC-82): one cell per deck with its letter, title, BPM, remaining time and a thin
progress bar, so the DJ can still see what is playing. A library row can be dropped on a
cell to load it to that deck, and a loaded cell can be dragged onto a playlist (deck_drag.py). Painted by hand from theme tokens (nothing to recolour)."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QFontMetrics, QPainter
from PySide6.QtWidgets import QApplication, QSizePolicy, QWidget

from . import theme
from .deck_drag import start_deck_drag
from .library_widget import TRACK_MIME_TYPE, decode_track_rows
from .widgets import _qc

STRIP_H = 60
GAP = 12


def format_remaining(sec: float) -> str:
    sec = max(0, int(sec))
    return f"−{sec // 60}:{sec % 60:02d}"


class DeckStrip(QWidget):
    track_row_dropped = Signal(int, str)    # library row, deck id

    def __init__(self, deck_ids: list[str], parent=None):
        super().__init__(parent)
        self.setFixedHeight(STRIP_H)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAcceptDrops(True)
        self.deck_ids = list(deck_ids)
        self.visible_ids = list(deck_ids)
        self.accent: dict[str, str] = {d: theme.GROOVE for d in deck_ids}
        self.state: dict[str, dict] = {d: self._empty() for d in deck_ids}
        self._drop_hover: str | None = None
        self._press: tuple[str, QPoint] | None = None
        self.setMouseTracking(True)

    @staticmethod
    def _empty() -> dict:
        return {"title": "", "bpm": 0.0, "remain": 0.0, "fraction": 0.0, "playing": False,
                "warning": False, "loaded": False}

    def set_visible_decks(self, ids: list[str]):
        self.visible_ids = [d for d in self.deck_ids if d in ids]
        self.update()

    def set_accent(self, deck_id: str, color: str):
        if self.accent.get(deck_id) != color:
            self.accent[deck_id] = color
            self.update()

    def set_deck(self, deck_id: str, *, title: str, bpm: float, remain: float, fraction: float,
                 playing: bool, warning: bool, loaded: bool):
        new = {"title": title, "bpm": bpm, "remain": remain, "fraction": max(0.0, min(1.0, fraction)),
               "playing": playing, "warning": warning, "loaded": loaded}
        if self.state.get(deck_id) != new:
            self.state[deck_id] = new
            self.update()

    # ---- geometry -----------------------------------------------------------------------
    def cell_rects(self) -> dict[str, QRectF]:
        n = len(self.visible_ids)
        if n == 0:
            return {}
        w = (self.width() - GAP * (n - 1)) / n
        return {d: QRectF(i * (w + GAP), 0, w, self.height()) for i, d in enumerate(self.visible_ids)}

    def deck_at(self, pos: QPointF) -> str | None:
        for d, r in self.cell_rects().items():
            if r.contains(pos):
                return d
        return None

    # ---- drag out (deck's track -> playlist) ------------------------------------------------
    def _draggable(self, deck_id: str | None) -> bool:
        st = self.state.get(deck_id) if deck_id else None
        return bool(st and st["loaded"] and st["title"])

    def mousePressEvent(self, e):  # noqa: N802
        deck = self.deck_at(e.position())
        self._press = (deck, e.position().toPoint()) if e.button() == Qt.LeftButton and self._draggable(deck) else None
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._press is not None and e.buttons() & Qt.LeftButton:
            deck, at = self._press
            if (e.position().toPoint() - at).manhattanLength() >= QApplication.startDragDistance():
                self._press = None
                start_deck_drag(self, deck, theme.DECK_LETTERS.get(deck, "?"), self.state[deck]["title"],
                                self.accent.get(deck, theme.GROOVE))
                return
        self.setCursor(Qt.OpenHandCursor if self._draggable(self.deck_at(e.position())) else Qt.ArrowCursor)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._press = None
        super().mouseReleaseEvent(e)

    # ---- drag and drop (library row -> deck) ------------------------------------------------
    def dragEnterEvent(self, e):  # noqa: N802
        if e.mimeData().hasFormat(TRACK_MIME_TYPE):
            e.acceptProposedAction()

    def dragMoveEvent(self, e):  # noqa: N802
        deck = self.deck_at(e.position())
        if deck != self._drop_hover:
            self._drop_hover = deck
            self.update()
        if deck is not None and e.mimeData().hasFormat(TRACK_MIME_TYPE):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragLeaveEvent(self, e):  # noqa: N802
        self._drop_hover = None
        self.update()

    def dropEvent(self, e):  # noqa: N802
        deck = self.deck_at(e.position())
        self._drop_hover = None
        self.update()
        data = e.mimeData().data(TRACK_MIME_TYPE)
        rows = decode_track_rows(data) if data else []
        if deck is not None and rows:
            self.track_row_dropped.emit(rows[0], deck)
            e.acceptProposedAction()

    # ---- painting -----------------------------------------------------------------------
    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        for deck_id, r in self.cell_rects().items():
            self._paint_cell(p, deck_id, r)
        p.end()

    def _paint_cell(self, p: QPainter, deck_id: str, r: QRectF):
        st = self.state[deck_id]
        p.setPen(Qt.NoPen)
        p.setBrush(_qc(theme.TILE))
        p.drawRoundedRect(r, 18, 18)
        if self._drop_hover == deck_id:
            p.setBrush(Qt.NoBrush)
            p.setPen(_qc(theme.INK))
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 17, 17)
            p.setPen(Qt.NoPen)
        # badge
        d = 32.0
        bx, by = r.left() + 14, r.top() + (r.height() - 8 - d) / 2 + 2
        p.setBrush(_qc(self.accent.get(deck_id, theme.GROOVE)))
        p.drawEllipse(QRectF(bx, by, d, d))
        p.setPen(_qc(theme.ON_ACCENT))
        p.setFont(theme.font(16, 800))
        p.drawText(QRectF(bx, by, d, d), Qt.AlignCenter, theme.DECK_LETTERS[deck_id])
        # remaining time (right)
        right = r.right() - 16
        remain_font = theme.font(18, 800)
        p.setFont(remain_font)
        remain = format_remaining(st["remain"]) if st["loaded"] else "−:--"
        rw = QFontMetrics(remain_font).horizontalAdvance("−8:88:88") + 2
        p.setPen(_qc(theme.WARNING if st["warning"] else (theme.INK if st["loaded"] else theme.SOFT)))
        top_h = r.height() - 14
        p.drawText(QRectF(right - rw, r.top() + 4, rw, top_h), Qt.AlignRight | Qt.AlignVCenter, remain)
        # title + BPM
        tx = bx + d + 12
        tw = max(10.0, right - rw - 12 - tx)
        title = st["title"] or "-"
        tf = theme.font(14, 800)
        p.setFont(tf)
        p.setPen(_qc(theme.INK if st["title"] else theme.SOFT))
        p.drawText(QPointF(tx, r.top() + 22), QFontMetrics(tf).elidedText(title, Qt.ElideRight, int(tw)))
        bf = theme.font(12, 700)
        p.setFont(bf)
        p.setPen(_qc(theme.MUTE))
        bpm = f"{st['bpm']:.2f} BPM" if st["bpm"] else "-- BPM"
        p.drawText(QPointF(tx, r.top() + 38), bpm + ("  ·  PLAYING" if st["playing"] else ""))
        # progress bar
        bar = QRectF(r.left() + 18, r.bottom() - 11, r.width() - 36, 4)
        p.setPen(Qt.NoPen)
        p.setBrush(_qc(theme.WELL))
        p.drawRoundedRect(bar, 2, 2)
        if st["fraction"] > 0:
            p.setBrush(_qc(theme.WARNING if st["warning"] else theme.INK))
            p.drawRoundedRect(QRectF(bar.left(), bar.top(), max(4.0, bar.width() * st["fraction"]), 4), 2, 2)
