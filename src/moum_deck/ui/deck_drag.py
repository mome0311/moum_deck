"""Dragging a deck's loaded track out of the deck (DEC-96): press on the deck's letter /
title (or a deck strip cell) and drag onto a playlist in the sidebar, or onto the track
list while a playlist is shown, to add the track to it. The drag carries only the deck id
(DECK_MIME_TYPE); the window looks the track up on drop."""
from __future__ import annotations

from PySide6.QtCore import QMimeData, QObject, QEvent, QPoint, QRectF, Qt
from PySide6.QtGui import QDrag, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from . import theme
from .library_watch import drag_in_progress
from .library_widget import DECK_MIME_TYPE
from .widgets import _qc


def decode_deck_id(data) -> str | None:
    """Deck id carried by a DECK_MIME_TYPE drag."""
    try:
        text = bytes(data).decode("utf-8").strip()
    except (TypeError, ValueError):
        return None
    return text or None


def _drag_pixmap(source: QWidget, letter: str, title: str, accent: str) -> QPixmap:
    font = theme.font(13, 700)
    fm = QFontMetrics(font)
    text = fm.elidedText(title, Qt.ElideRight, 260)
    w, h = 44 + fm.horizontalAdvance(text) + 16, 32
    dpr = source.devicePixelRatioF()
    pm = QPixmap(int(w * dpr), int(h * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(_qc(theme.TILE))
    p.drawRoundedRect(QRectF(0, 0, w, h), h / 2, h / 2)
    p.setBrush(_qc(accent))
    p.drawEllipse(QRectF(5, 5, 22, 22))
    p.setFont(theme.font(11, 800))
    p.setPen(_qc(theme.ON_ACCENT))
    p.drawText(QRectF(5, 5, 22, 22), Qt.AlignCenter, letter)
    p.setFont(font)
    p.setPen(_qc(theme.INK))
    p.drawText(QRectF(36, 0, w - 44, h), Qt.AlignVCenter | Qt.AlignLeft, text)
    p.end()
    return pm


def start_deck_drag(source: QWidget, deck_id: str, letter: str, title: str, accent: str):
    """Run the drag (blocks until it is dropped or cancelled)."""
    mime = QMimeData()
    mime.setData(DECK_MIME_TYPE, deck_id.encode("utf-8"))
    drag = QDrag(source)
    drag.setMimeData(mime)
    pm = _drag_pixmap(source, letter, title, accent)
    drag.setPixmap(pm)
    drag.setHotSpot(QPoint(16, 16))
    with drag_in_progress():          # no library reload from another process mid-drag
        drag.exec(Qt.CopyAction)


class DeckDragFilter(QObject):
    """Event filter for a deck's header widgets: a left-button press followed by a move past
    the start-drag distance drags the deck's track. `info()` returns (deck_id, letter,
    title, accent) or None when nothing is loaded (then the press is left alone)."""

    def __init__(self, info, parent=None):
        super().__init__(parent)
        self._info = info
        self._press: QPoint | None = None

    def eventFilter(self, obj, event):  # noqa: N802 - Qt override
        t = event.type()
        if t == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self._press = event.globalPosition().toPoint()
        elif t == QEvent.MouseMove and self._press is not None and event.buttons() & Qt.LeftButton:
            moved = (event.globalPosition().toPoint() - self._press).manhattanLength()
            if moved >= QApplication.startDragDistance():
                self._press = None
                info = self._info()
                if info is not None:
                    start_deck_drag(obj, *info)
                    return True
        elif t == QEvent.MouseButtonRelease:
            self._press = None
        return False
