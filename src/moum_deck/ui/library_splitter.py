"""Draggable divider between the deck area (top) and the library (bottom), DEC-82.

The library keeps the height the user dragged it to when the window is resized (the decks
take the difference); until the handle has been dragged it follows the design proportion.
Double-click on the handle = back to that default. The decks can never be squeezed below
their own minimum size (QSplitter honours the minimum sizes of its children), and the
library has its own minimum (a few rows)."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QSplitter, QSplitterHandle, QWidget

from . import theme
from .i18n import tip, tr
from .widgets import _qc

HANDLE_H = 16        # logical px; replaces the plain 16 px gap the layout had before


class _Handle(QSplitterHandle):
    def __init__(self, orientation, parent):
        super().__init__(orientation, parent)
        self._hover = False
        self._down = False
        self.setAttribute(Qt.WA_Hover, True)
        tip(self, tr("Drag to resize the library - double-click to reset"))

    def enterEvent(self, e):  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):  # noqa: N802
        self._down = True
        self.splitter().drag_started()
        self.update()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._down = False
        self.update()
        super().mouseReleaseEvent(e)
        self.splitter().drag_finished()

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self.splitter().reset_to_default()
        e.accept()

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        pressed = self._down
        p.setBrush(_qc(theme.INK if pressed else (theme.MUTE if self._hover else theme.GROOVE)))
        w, h = 64.0, 4.0
        p.drawRoundedRect(QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h), h / 2, h / 2)
        p.end()


class LibrarySplitter(QSplitter):
    library_height_changed = Signal(int)   # the user dragged the handle: new library height
    reset_requested = Signal()             # double-click: back to the default proportion

    def __init__(self, top: QWidget, library: QWidget, default_weights: tuple[int, int] = (440, 280),
                 parent=None):
        super().__init__(Qt.Vertical, parent)
        self.top_widget, self.library_widget = top, library
        self._weights = default_weights
        # the default proportion still gives the library at least this much when the decks
        # can spare it (a callable: the height that shows a few full rows, see MainWindow)
        self.default_min_library: Callable[[], int] | None = None
        self._wanted: int | None = None
        self._dragging = False
        self._dirty = False
        self.setHandleWidth(HANDLE_H)
        self.setChildrenCollapsible(False)
        self.setOpaqueResize(True)
        self.addWidget(top)
        self.addWidget(library)
        self.splitterMoved.connect(self._on_moved)

    def createHandle(self):  # noqa: N802
        return _Handle(self.orientation(), self)

    # ---- the remembered height -----------------------------------------------------------
    def wanted_library_height(self) -> int | None:
        return self._wanted

    def set_library_height(self, height: int | None):
        """Library height to keep (None = default proportion); applied now and after every resize."""
        self._wanted = int(height) if height else None
        self.apply_height()

    def library_height(self) -> int:
        return self.library_widget.height()

    def default_library_height(self) -> int:
        avail = max(0, self.height() - self.handleWidth())
        a, b = self._weights
        share = round(avail * b / (a + b))
        if self.default_min_library is not None:
            share = max(share, self.default_min_library())
        return share

    def reset_to_default(self):
        self._wanted = None
        self.apply_height()
        self.reset_requested.emit()

    def _limits(self) -> tuple[int, int]:
        """(smallest, largest) library height that still leaves the decks their minimum."""
        avail = max(0, self.height() - self.handleWidth())
        lib_min = max(self.library_widget.minimumHeight(), self.library_widget.minimumSizeHint().height())
        top_min = max(self.top_widget.minimumHeight(), self.top_widget.minimumSizeHint().height())
        return lib_min, max(lib_min, avail - top_min)

    def apply_height(self):
        if self.top_widget.isHidden() or self.library_widget.isHidden() or self.height() <= 0:
            return
        avail = max(0, self.height() - self.handleWidth())
        lo, hi = self._limits()
        want = self._wanted if self._wanted is not None else self.default_library_height()
        lib = max(lo, min(hi, want))
        self.setSizes([max(0, avail - lib), lib])

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self.apply_height()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        QTimer.singleShot(0, self, self.apply_height)    # (context = self: no call once deleted) the children's minimum sizes settle after the first layout

    def _on_moved(self, _pos: int, _index: int):
        self._wanted = self.sizes()[1]
        if self._dragging:
            self._dirty = True            # saved once, when the mouse is released
        else:
            self.library_height_changed.emit(self._wanted)

    def drag_started(self):
        self._dragging = True

    def drag_finished(self):
        """Mouse released on the handle: emit the final height once (not on every move)."""
        self._dragging = False
        if self._dirty:
            self._dirty = False
            if self._wanted is not None:
                self.library_height_changed.emit(self._wanted)
