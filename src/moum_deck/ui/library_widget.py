"""Library browser, v4 (`LibraryV4.dc.html`): sidebar tile (SOURCES / PLAYLISTS /
HISTORY), paper list tile with a two-line heading + search pill and a borderless grid of
tracks, and the selected-track detail tile (F-14, F-15, F-16).

Rows can be dragged onto any deck (TRACK_MIME_TYPE), double-clicked (deck A) or loaded
from the right-click menu."""
from __future__ import annotations

import operator
import zlib
from collections.abc import Sequence

from PySide6.QtCore import QAbstractTableModel, QItemSelection, QItemSelectionModel, QMimeData, QModelIndex, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QInputDialog, QLineEdit,
    QMenu, QMessageBox, QScrollArea, QStyle, QStyledItemDelegate, QTableView, QVBoxLayout, QWidget,
)

from ..library.models import Track
from ..library.sorting import SORT_KEYS, move_rows, shift_rows, sort_order
from . import i18n, theme
from .artwork_cache import artwork_cache
from .i18n import tip, tr, trn
from .library_watch import drag_in_progress
from .widgets import Pill, Tile, dispose, TwoLineHeading, hbox, label, small_label

# Custom MIME type used to drag library rows onto a DeckWidget (see deck_widget.py's
# dragEnterEvent/dropEvent) or onto a playlist in the sidebar. The payload is a
# comma-separated list of row indices into TrackTableModel.tracks; the first one is the
# row the drag started from (a deck loads only that one), the playlist gets all of them.
TRACK_MIME_TYPE = "application/x-moumdeck-track-row"
# a deck's loaded track dragged out of the deck (ui/deck_drag.py): carries the deck id
DECK_MIME_TYPE = "application/x-moumdeck-deck"

# (key, header, width) - width: int = fixed px, float = fr share (README column grid
# `22px 24px minmax(0,2fr) minmax(0,1.4fr) 60px 40px minmax(0,1fr) 76px 44px 70px`)
COLUMNS = [
    ("index", "#", 22), ("art", "", 24), ("title", "TITLE", 2.0), ("artist", "ARTIST", 1.4),
    ("album", "ALBUM", 1.4), ("bpm", "BPM", 60), ("musical_key", "KEY", 40), ("genre", "GENRE", 0.8), ("rating", "RATING", 76),
    ("duration_sec", "TIME", 44), ("added_at", "ADDED", 84), ("source", "SOURCE", 70),
]
SORTABLE = {"title", "artist", "album", "bpm", "musical_key", "genre", "rating", "duration_sec", "added_at"}
# columns whose first click sorts descending (newest first is what you want for "added")
DESCENDING_FIRST = {"added_at"}
COLUMN_GAP = 12
ROW_H = 30
ROW_H_FULL = 38      # library view (decks hidden): taller rows


def _format_added(stamp: str) -> str:
    """Stored ISO timestamp (UTC) -> local date for the ADDED column."""
    if not stamp:
        return ""
    try:
        from datetime import datetime
        return datetime.fromisoformat(stamp).astimezone().strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return stamp[:10]


def _format_duration(sec: float) -> str:
    sec = int(sec or 0)
    return f"{sec // 60}:{sec % 60:02d}"


def art_color_for(track: Track) -> str:
    """Placeholder album art: a stable colour from the album/artist (README Assets:
    temporary flat colours until real artwork is wired in)."""
    key = (track.album or track.artist or track.title or "").encode("utf-8")
    return theme.ART_COLORS[zlib.crc32(key) % len(theme.ART_COLORS)]


class _Permuted(Sequence):
    """`base[perm[i]]` without building the permuted list: the rows' source labels and file
    paths are only needed for the few rows on screen, so a 20,000-row list pays for the
    handful it actually paints (the paths are built lazily by the caller)."""

    def __init__(self, base: Sequence, perm: list[int]):
        self._base = base
        self._perm = perm

    def __len__(self):
        return len(self._perm)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self._base[j] for j in self._perm[i]]
        return self._base[self._perm[i]]


class TrackTableModel(QAbstractTableModel):
    _FLAGS = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemNeverHasChildren | Qt.ItemIsDragEnabled

    def __init__(self, tracks: list[Track] | None = None, parent=None):
        super().__init__(parent)
        self.tracks = tracks or []
        self.sources: Sequence[str] = []
        self.paths: Sequence[str] = []     # absolute file path per row (for album art); may be lazy
        self.loaded: dict[tuple, tuple[str, str]] = {}   # (id, rel_path) -> (deck letter, colour)
        self.sort_key = ""             # "" = default order (no header arrow)
        self.sort_desc = False
        self.drag_primary_row = -1     # row under the cursor when the drag started
        self.drag_tracks: list[Track] = []   # the rows at the moment the last drag started
        self._cells: dict[int, tuple] = {}              # row -> formatted texts (cleared on any change)
        self._row_of: dict[tuple, int] | None = None    # (id, rel_path) -> row, built on demand

    @staticmethod
    def _keys(tracks: list[Track]) -> list[tuple]:
        return [(t.id, t.rel_path) for t in tracks]

    def row_of(self, track_id: int, rel_path: str) -> int | None:
        if self._row_of is None:
            self._row_of = {(t.id, t.rel_path): i for i, t in enumerate(self.tracks)}
        return self._row_of.get((track_id, rel_path))

    def set_tracks(self, tracks: list[Track], sources: Sequence[str] | None = None,
                   paths: Sequence[str] | None = None) -> bool:
        """Replace the rows. Returns True if the model was reset; when only the field values
        changed (same rows in the same order - e.g. the periodic refresh while a scan or
        analysis runs) the rows are patched in place instead, so the user's selection and a
        double-click in progress are not thrown away."""
        old = self.tracks
        same = len(tracks) == len(old) and (
            all(map(operator.is_, tracks, old))
            or all(a.id == b.id and a.rel_path == b.rel_path for a, b in zip(tracks, old)))
        self._cells.clear()
        if same:
            self.tracks = tracks
            self.sources = sources if sources is not None else []
            self.paths = paths if paths is not None else []
            if tracks:
                self.dataChanged.emit(self.index(0, 0), self.index(len(tracks) - 1, len(COLUMNS) - 1))
            return False
        self.beginResetModel()
        self.tracks = tracks
        self.sources = sources if sources is not None else []
        self.paths = paths if paths is not None else []
        self._row_of = None
        self.endResetModel()
        return True

    def row_changed(self, row: int):
        """A row's track fields were patched in place: repaint it."""
        self._cells.pop(row, None)
        self.dataChanged.emit(self.index(row, 0), self.index(row, len(COLUMNS) - 1))

    def path_at(self, row: int) -> str | None:
        return self.paths[row] if 0 <= row < len(self.paths) else None

    def rowCount(self, parent=QModelIndex()):  # noqa: N802
        return len(self.tracks)

    def columnCount(self, parent=QModelIndex()):  # noqa: N802
        return len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):  # noqa: N802
        if role != Qt.DisplayRole or orientation != Qt.Horizontal:
            return None
        key, text, _w = COLUMNS[section]
        text = tr(text) if text else text
        if key == self.sort_key and key:
            return f"{text} {'↓' if self.sort_desc else '↑'}"
        return text

    def _row_texts(self, row: int) -> tuple:
        """Formatted cell texts of one row, computed on first paint and kept until the row changes."""
        track = self.tracks[row]
        rating = int(track.rating or 0)
        texts = (
            str(row + 1), "", track.title if track.title is not None else "",
            track.artist if track.artist is not None else "", track.album if track.album is not None else "",
            f"{track.bpm:.2f}" if track.bpm else "", track.musical_key if track.musical_key is not None else "",
            track.genre if track.genre is not None else "", "★" * rating + "☆" * (5 - rating),
            _format_duration(track.duration_sec), _format_added(track.file_added_at or track.added_at),
            self.sources[row] if row < len(self.sources) else "",
        )
        self._cells[row] = texts
        return texts

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if role != Qt.DisplayRole or not index.isValid():
            return None
        row = index.row()
        texts = self._cells.get(row)
        if texts is None:
            texts = self._row_texts(row)
        return texts[index.column()]

    def track_at(self, row: int) -> Track | None:
        return self.tracks[row] if 0 <= row < len(self.tracks) else None

    # ---- drag-and-drop (row -> deck) -----------------------------------------------------
    def mimeTypes(self):  # noqa: N802
        return [TRACK_MIME_TYPE]

    def flags(self, index: QModelIndex):
        if not index.isValid():
            return super().flags(index)              # the empty area still accepts reorder drops
        return self._FLAGS

    def mimeData(self, indexes):  # noqa: N802
        rows = sorted({i.row() for i in indexes if i.isValid()})
        if not rows:
            return None
        if self.drag_primary_row in rows:
            rows.remove(self.drag_primary_row)
            rows.insert(0, self.drag_primary_row)
        # the rows are numbers into the list as it is now; the list may be re-ordered / refreshed
        # before the drop (a scan's periodic refresh), so remember which tracks they were
        self.drag_tracks = list(self.tracks)
        mime = QMimeData()
        mime.setData(TRACK_MIME_TYPE, ",".join(str(r) for r in rows).encode("utf-8"))
        return mime


def decode_track_rows(data) -> list[int]:
    """Row indices carried by a TRACK_MIME_TYPE drag (see the comment above)."""
    try:
        return [int(x) for x in bytes(data).decode("utf-8").split(",") if x.strip()]
    except ValueError:
        return []


class _TrackTable(QTableView):
    """Track grid. Besides starting drags (-> deck / sidebar playlist) it accepts its own
    drags as an internal "move rows" reorder while `reorder_enabled()` is true (a playlist
    shown in playlist order); the drop target is drawn as a line between rows."""

    def __init__(self):
        super().__init__()
        self.reorder_enabled = lambda: False
        self.reorder_blocked_reason = None   # callable() -> str | None: why a drag can't reorder
        self.on_reorder = None        # callable(rows: list[int], insert_before: int)
        self.on_shift = None          # callable(delta: int) - Alt+Up / Alt+Down
        self.on_remove = None         # callable() -> bool - Del / Backspace (remove from playlist)
        self.on_deck_drop = None      # callable(deck_id) -> bool: a deck dropped here (playlist shown)
        self.accepts_deck_drop = lambda: False
        self._drop_line: int | None = None
        self._deck_drop_hover = False

    def mousePressEvent(self, e):  # noqa: N802
        index = self.indexAt(e.position().toPoint())
        self.model().drag_primary_row = index.row() if index.isValid() else -1
        super().mousePressEvent(e)

    def startDrag(self, actions):  # noqa: N802
        try:
            with drag_in_progress():             # no library reload from another process mid-drag
                super().startDrag(actions)       # blocks until the drop (or cancel) is done
        finally:
            self.model().drag_tracks = []        # the row numbers in the MIME are spent

    def keyPressEvent(self, e):  # noqa: N802
        if (e.modifiers() & Qt.AltModifier and e.key() in (Qt.Key_Up, Qt.Key_Down)
                and self.on_shift is not None and self.reorder_enabled()):
            self.on_shift(-1 if e.key() == Qt.Key_Up else 1)
            e.accept()
            return
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.on_remove is not None:
            if self.on_remove():
                e.accept()
                return
        super().keyPressEvent(e)

    def _accepts(self, e) -> bool:
        return (self.on_reorder is not None and self.reorder_enabled()
                and e.source() is self and e.mimeData().hasFormat(TRACK_MIME_TYPE))

    def insert_row_at(self, pos) -> int:
        """Row index a drop at viewport `pos` would insert before (rowCount = at the end)."""
        n = self.model().rowCount()
        index = self.indexAt(pos)
        if not index.isValid():
            return n if pos.y() > 0 else 0
        rect = self.visualRect(index)
        return index.row() + (1 if pos.y() > rect.center().y() else 0)

    def _set_drop_line(self, row: int | None):
        if row != self._drop_line:
            self._drop_line = row
            self.viewport().update()

    def _accepts_deck(self, e) -> bool:
        return (self.on_deck_drop is not None and self.accepts_deck_drop()
                and e.mimeData().hasFormat(DECK_MIME_TYPE))

    def _set_deck_hover(self, on: bool):
        if on != self._deck_drop_hover:
            self._deck_drop_hover = on
            self.viewport().update()

    def dragEnterEvent(self, e):  # noqa: N802
        if self._accepts_deck(e):
            self._set_deck_hover(True)
            e.acceptProposedAction()
        elif self._accepts(e):
            e.acceptProposedAction()
        else:
            if (e.source() is self and self.on_reorder is not None and self.reorder_blocked_reason is not None):
                reason = self.reorder_blocked_reason()
                if reason:
                    from PySide6.QtWidgets import QToolTip
                    QToolTip.showText(self.mapToGlobal(e.position().toPoint()), reason, self)
            e.ignore()

    def dragMoveEvent(self, e):  # noqa: N802
        if self._accepts_deck(e):
            e.acceptProposedAction()
            return
        if not self._accepts(e):
            e.ignore()
            self._set_drop_line(None)
            return
        pos = e.position().toPoint()
        self._set_drop_line(self.insert_row_at(pos))
        bar = self.verticalScrollBar()
        if pos.y() < 24:
            bar.setValue(bar.value() - 14)
        elif pos.y() > self.viewport().height() - 24:
            bar.setValue(bar.value() + 14)
        e.acceptProposedAction()

    def dragLeaveEvent(self, e):  # noqa: N802
        self._set_drop_line(None)
        self._set_deck_hover(False)
        super().dragLeaveEvent(e)

    def dropEvent(self, e):  # noqa: N802
        if self._accepts_deck(e):
            self._set_deck_hover(False)
            deck_id = bytes(e.mimeData().data(DECK_MIME_TYPE)).decode("utf-8", "replace").strip()
            if deck_id:
                e.acceptProposedAction()
                self.on_deck_drop(deck_id)
            return
        if not self._accepts(e):
            self._set_drop_line(None)
            e.ignore()
            return
        before = self.insert_row_at(e.position().toPoint())
        self._set_drop_line(None)
        rows = decode_track_rows(e.mimeData().data(TRACK_MIME_TYPE))
        e.acceptProposedAction()
        self.on_reorder(rows, before)

    def paintEvent(self, e):  # noqa: N802
        super().paintEvent(e)
        if self._deck_drop_hover:
            p = QPainter(self.viewport())
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(theme.INK), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.viewport().rect()).adjusted(1, 1, -1, -1), 10, 10)
            p.end()
        if self._drop_line is None:
            return
        n = self.model().rowCount()
        if n == 0:
            return
        if self._drop_line >= n:
            y = self.visualRect(self.model().index(n - 1, 0)).bottom()
        else:
            y = self.visualRect(self.model().index(self._drop_line, 0)).top()
        p = QPainter(self.viewport())
        p.setPen(QPen(QColor(theme.INK), 2))
        p.drawLine(0, y, self.viewport().width(), y)
        p.end()


class _RowDelegate(QStyledItemDelegate):
    """Borderless rows; the selected row is one raised rounded (10px) band."""

    def __init__(self, view: QTableView, model: TrackTableModel):
        super().__init__(view)
        self.view = view
        self.model = model
        self.font_row = theme.font(13, 500)
        self.font_title = theme.font(13, 700)
        self._metrics = {}
        self._colors: dict[str, QColor] = {}
        self._theme_stamp = None

    def _color(self, name: str) -> QColor:
        c = self._colors.get(name)
        if c is None:
            c = self._colors[name] = QColor(name)
        return c

    def _fm(self, font) -> QFontMetrics:
        fm = self._metrics.get(id(font))
        if fm is None:
            fm = self._metrics[id(font)] = QFontMetrics(font)
        return fm

    def paint(self, painter: QPainter, option, index: QModelIndex):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(option.rect)
        row = index.row()
        selected = bool(option.state & QStyle.State_Selected)
        if selected:
            first = self.view.visualRect(self.model.index(row, 0))
            last = self.view.visualRect(self.model.index(row, len(COLUMNS) - 1))
            band = QRectF(first.left(), first.top() + 1, last.right() - first.left(), first.height() - 2)
            painter.setClipRect(rect)
            painter.setPen(Qt.NoPen)
            painter.setBrush(self._color(theme.RAISED))
            painter.drawRoundedRect(band, 10, 10)
            painter.setClipping(False)
        col = index.column()
        key = COLUMNS[col][0]
        track = self.model.track_at(row)
        if key == "art" and track is not None:
            s = 22
            target = QRectF(rect.left(), rect.center().y() - s / 2, s, s)
            pm = artwork_cache().pixmap(self.model.path_at(row), s, radius=6,
                                        dpr=self.view.devicePixelRatioF())
            if pm is not None:
                painter.drawPixmap(target.topLeft(), pm)
            else:
                painter.setPen(Qt.NoPen)
                painter.setBrush(self._color(art_color_for(track)))
                painter.drawRoundedRect(target, 6, 6)
            painter.restore()
            return
        text = self.model.data(index) or ""
        color = theme.INK
        font = self.font_title if key == "title" else self.font_row
        if key == "index" and track is not None:
            loaded = self.model.loaded.get((track.id, track.rel_path))
            if loaded:
                text, color = loaded
                font = self.font_title
            else:
                color = theme.MUTE
        painter.setFont(font)
        painter.setPen(self._color(color))
        r = rect.adjusted(0 if key != "index" else 2, 0, -2, 0)
        elided = self._fm(font).elidedText(text, Qt.ElideRight, int(r.width())) if text else ""
        painter.drawText(r, Qt.AlignVCenter | Qt.AlignLeft, elided)
        painter.restore()


class _ArtworkView(Tile):
    """Cover image (rounded) for the detail panel; placeholder colour until it loads."""

    def __init__(self, color: str, radius: int):
        super().__init__(color, radius)
        self.path: str | None = None
        artwork_cache().ready.connect(self._on_ready)

    def set_path(self, path: str | None):
        self.path = str(path) if path else None
        self.update()

    def _on_ready(self, path: str):
        if path == self.path:
            self.update()

    def paintEvent(self, event):  # noqa: N802
        pm = artwork_cache().pixmap(self.path, self.width(), radius=self.radius,
                                    dpr=self.devicePixelRatioF()) if self.path else None
        if pm is None:
            super().paintEvent(event)
            return
        p = QPainter(self)
        p.drawPixmap(0, 0, pm)
        p.end()


class _ProgressBar(QWidget):
    """Slim determinate gauge (ink fill on a groove) for background library jobs.
    total <= 0 means "unknown yet" and is drawn as an empty groove."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._value = 0
        self._total = 0
        self.setFixedHeight(8)
        self.setMinimumWidth(80)

    def set_progress(self, value: int, total: int):
        self._value, self._total = value, total
        self.update()

    def fraction(self) -> float:
        return 0.0 if self._total <= 0 else max(0.0, min(1.0, self._value / self._total))

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.WELL))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        f = self.fraction()
        if f > 0:
            p.setBrush(QColor(theme.INK))
            p.drawRoundedRect(QRectF(r.x(), r.y(), max(r.height(), r.width() * f), r.height()),
                              r.height() / 2, r.height() / 2)


class _SidebarRow(QWidget):
    def __init__(self, text: str, meta: str, on_click, on_context=None, muted: bool = False, on_drop=None,
                 on_deck_drop=None):
        super().__init__()
        self.selected = False
        self.drop_hover = False
        self._on_drop = on_drop          # callable(list[int] rows) - playlists accept dragged tracks
        self._on_deck_drop = on_deck_drop   # callable(deck_id) - ... and a deck's loaded track
        if on_drop is not None or on_deck_drop is not None:
            self.setAcceptDrops(True)
        self._on_click = on_click
        self._on_context = on_context
        self.name = text
        self.text_label = label(text, 14, 500, theme.MUTE if muted else theme.INK)
        self.meta_label = label(meta, 12, 500, theme.MUTE)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 5, 10, 5)
        lay.addWidget(self.text_label, 1)
        lay.addWidget(self.meta_label)
        self.setCursor(Qt.PointingHandCursor)

    def set_selected(self, on: bool):
        self.selected = on
        self.text_label.setFont(theme.font(14, 700 if on else 500))
        self.update()

    def paintEvent(self, e):  # noqa: N802
        if self.selected or self.drop_hover:
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.PAPER))
            p.drawRoundedRect(QRectF(self.rect()), 10, 10)
            if self.drop_hover:
                p.setBrush(Qt.NoBrush)
                p.setPen(QColor(theme.INK))
                p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 10, 10)
            p.end()

    def _accepts(self, e) -> bool:
        md = e.mimeData()
        return ((self._on_drop is not None and md.hasFormat(TRACK_MIME_TYPE))
                or (self._on_deck_drop is not None and md.hasFormat(DECK_MIME_TYPE)))

    def dragEnterEvent(self, e):  # noqa: N802
        if self._accepts(e):
            self.drop_hover = True
            self.update()
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):  # noqa: N802
        self.drop_hover = False
        self.update()

    def dropEvent(self, e):  # noqa: N802
        self.drop_hover = False
        self.update()
        md = e.mimeData()
        if self._on_drop is not None and md.hasFormat(TRACK_MIME_TYPE):
            self._on_drop(decode_track_rows(md.data(TRACK_MIME_TYPE)))
            e.acceptProposedAction()
        elif self._on_deck_drop is not None and md.hasFormat(DECK_MIME_TYPE):
            deck_id = bytes(md.data(DECK_MIME_TYPE)).decode("utf-8", "replace").strip()
            if deck_id:
                e.acceptProposedAction()
                self._on_deck_drop(deck_id)

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton and self._on_click:
            self._on_click()
        elif e.button() == Qt.RightButton and self._on_context:
            self._on_context(e.globalPosition().toPoint())


class _Stars(QWidget):
    def __init__(self, on_click):
        super().__init__()
        self.rating = 0
        self._on_click = on_click
        self.setFixedSize(5 * 16, 22)
        self.setCursor(Qt.PointingHandCursor)

    def set_rating(self, r: int):
        self.rating = r
        self.update()

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setFont(theme.font(16, 500))
        p.setPen(QColor(theme.INK))
        for i in range(5):
            p.drawText(QRectF(i * 16, 0, 16, 22), Qt.AlignCenter, "★" if i < self.rating else "☆")
        p.end()

    def mousePressEvent(self, e):  # noqa: N802
        self._on_click(int(e.position().x() // 16) + 1)


class LibraryWidget(QWidget):
    search_changed = Signal(str)
    sort_state_changed = Signal(str, bool)      # (column key or "" for default order, descending)
    view_order_changed = Signal()          # rows re-ordered on screen only (sort inside a playlist; not saved)
    load_to_deck_requested = Signal(Track, str)   # track, deck_id
    scan_folder_requested = Signal(str)
    itunes_import_requested = Signal(str)
    playlist_selected = Signal(object)             # playlist_id or None
    genre_edited = Signal(Track, str)              # track, new genre
    rating_changed = Signal(Track, int)            # track, new rating (0-5)
    preview_requested = Signal(Track)
    new_playlist_requested = Signal(str)           # name
    rename_playlist_requested = Signal(object, str)  # playlist_id, new name
    delete_playlist_requested = Signal(object)       # playlist_id
    duplicate_playlist_requested = Signal(object)    # playlist_id (a deck copy to edit)
    add_to_playlist_requested = Signal(Track, object)  # track, playlist_id
    tracks_dropped_on_playlist = Signal(list, object)  # [Track] dragged from the list, playlist_id
    deck_dropped_on_playlist = Signal(str, object)     # deck id (its loaded track dragged out), playlist_id
    analyze_tracks_requested = Signal(list)         # [Track] - re-analyse these (BPM/key/waveform)
    analyze_all_requested = Signal()                # every not-yet-analysed track
    job_cancel_requested = Signal()                 # Cancel on the progress gauge
    playlist_order_changed = Signal(object, list)   # playlist_id, [Track] in the new playlist order
    export_setlist_requested = Signal(object)       # playlist_id (as stored in the DB): Export setlist image
    remove_from_playlist_requested = Signal(object, list)  # playlist_id, [Track] to take out of it
    full_view_toggled = Signal()                    # the FULL / BACK pill: library view on or off (DEC-82)

    def __init__(self, deck_ids: list[str], parent=None):
        super().__init__(parent)
        self.deck_ids = deck_ids
        self.visible_deck_ids = list(deck_ids)
        self._selected_track: Track | None = None
        self._playlists: list = []
        self._selected_key: object = "source:0"
        self._list_title = tr("Collection")
        self._selected_source = ""          # source label / art path of the track in the detail panel
        self._detail_compact = False        # short library: the detail panel drops its tag chips
        self._selected_art = None
        self._selected_playlist_id = None   # set while a playlist is shown in the list
        self._sort_key = ""                 # "" = default order (album order / playlist order)
        self._sort_desc = False
        # the header sort chosen for the collection / USB / history lists (saved in settings).
        # A playlist always opens in its own order - otherwise a sort picked once in the
        # collection (e.g. BPM) silently disabled reordering in every playlist.
        self._collection_sort: tuple[str, bool] = ("", False)
        self._base: tuple[list, list, list] = ([], [], [])   # rows as supplied (unsorted)

        # ---- left sidebar -----------------------------------------------------
        self.sidebar_tile = Tile(theme.TILE, 24)
        self.sidebar_tile.setMinimumWidth(190); self.sidebar_tile.setMaximumWidth(240)
        self._sidebar_inner = QWidget()
        self._sidebar_inner.setStyleSheet("background:transparent;")
        self._sidebar_layout = QVBoxLayout(self._sidebar_inner)
        self._sidebar_layout.setContentsMargins(0, 0, 0, 0)
        self._sidebar_layout.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setStyleSheet("QScrollArea{background:transparent;} QScrollArea > QWidget > QWidget{background:transparent;}")
        scroll.setWidget(self._sidebar_inner)
        sb = QVBoxLayout(self.sidebar_tile)
        sb.setContentsMargins(8, 16, 8, 12)
        sb.addWidget(scroll)
        self._sidebar_rows: dict[object, _SidebarRow] = {}
        self._sidebar_stamp = None

        # ---- center: paper list tile -----------------------------------------------------
        self.list_tile = Tile(theme.PAPER, 24)
        self.heading = TwoLineHeading(tr("Collection"), trn("{n} track · {order}", "{n} tracks · {order}", 0, order=tr("Album order")), 20)
        self.playlist_title = self.heading
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText(tr("Search title, artist, genre, key"))
        self.search_box.setFixedHeight(38); self.search_box.setMinimumWidth(160); self.search_box.setMaximumWidth(380)
        self.search_box.setStyleSheet(
            f"QLineEdit{{background:{theme.GROUND}; border:none; border-radius:19px; padding:0 16px; font-size:13px;}}")
        self.search_box.textChanged.connect(self.search_changed)
        self.count_label = self.heading   # legacy name

        self.model = TrackTableModel()
        self.table = _TrackTable()
        self.table.setModel(self.model)
        self.table.reorder_enabled = self.reorder_enabled
        self.table.on_remove = self._remove_key_pressed
        self.table.reorder_blocked_reason = self.reorder_blocked_reason
        self.table.on_reorder = self._reorder_rows
        # a deck dragged onto the list while a playlist is shown: add its track to that playlist
        self.table.accepts_deck_drop = lambda: self._selected_playlist_id is not None
        self.table.on_deck_drop = lambda deck_id: self.deck_dropped_on_playlist.emit(
            deck_id, self._selected_playlist_id)
        self.table.on_shift = self.move_selected
        self.table.setItemDelegate(_RowDelegate(self.table, self.model))
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.ExtendedSelection)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(ROW_H)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Fixed)
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        header.setFixedHeight(26)
        header.setStyleSheet(f"QHeaderView::section{{background:{theme.PAPER}; color:{theme.MUTE}; border:none; "
                             f"padding:0; font-size:11px; font-weight:700;}}")
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self._on_header_clicked)
        self.table.setStyleSheet(f"QTableView{{background:{theme.PAPER}; border:none;}}")
        # repaint the list when a row's cover finishes loading (coalesced)
        self._art_repaint = QTimer(self)
        self._art_repaint.setSingleShot(True)
        self._art_repaint.setInterval(60)
        self._art_repaint.timeout.connect(self.table.viewport().update)
        artwork_cache().ready.connect(lambda _p: self._art_repaint.start())
        self.table.setDragEnabled(True)
        self.table.setDragDropMode(QAbstractItemView.DragDrop)   # drops = playlist reorder only
        self.table.setDropIndicatorShown(False)                    # the table paints its own line
        self.table.doubleClicked.connect(self._on_row_double_clicked)
        self.table.clicked.connect(self._on_row_clicked)
        self.table.selectionModel().currentRowChanged.connect(lambda cur, _prev: self._on_row_clicked(cur))
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)

        lt = QVBoxLayout(self.list_tile)
        lt.setContentsMargins(20, 16, 20, 8)
        lt.setSpacing(8)
        self._list_layout = lt
        self._short = False
        self.analyze_all_button = Pill(tr("ANALYZE ALL"), height=30, px=11, variant="secondary")
        tip(self.analyze_all_button, tr("Analyse BPM / key / waveform of every track not analysed yet"))
        self.analyze_all_button.clicked.connect(lambda: self.analyze_all_requested.emit())
        self.export_setlist_button = Pill(tr("SETLIST IMAGE..."), height=30, px=11, variant="secondary")
        tip(self.export_setlist_button, tr("Export this playlist as a setlist image"))
        self.export_setlist_button.clicked.connect(self._emit_export_setlist)
        self.export_setlist_button.hide()
        self.view_button = Pill(tr("FULL"), height=30, px=11, variant="secondary")
        tip(self.view_button, tr("Library view: hide the decks and use the whole window (Ctrl+L, Esc to go back)"))
        self.view_button.clicked.connect(lambda: self.full_view_toggled.emit())
        self.full_view = False
        lt.addLayout(hbox(self.heading, self.search_box, self.export_setlist_button, self.analyze_all_button,
                          self.view_button, spacing=12))

        # progress gauge for background jobs (scan / import / bulk analysis); hidden when idle
        self.progress_row = QWidget()
        self.progress_row.setStyleSheet("background:transparent;")
        self.progress_label = label("", px=12, weight=600, color=theme.MUTE)
        self.progress_label.setMinimumWidth(120)
        self.progress_bar = _ProgressBar()
        self.progress_cancel = Pill(tr("CANCEL"), height=24, px=10, variant="dotted")
        self.progress_cancel.clicked.connect(lambda: self.job_cancel_requested.emit())
        pr = QHBoxLayout(self.progress_row)
        pr.setContentsMargins(0, 0, 0, 0)
        pr.setSpacing(12)
        pr.addWidget(self.progress_label, 2)
        pr.addWidget(self.progress_bar, 3)
        pr.addWidget(self.progress_cancel)
        self.progress_row.hide()
        lt.addWidget(self.progress_row)
        lt.addWidget(self.table, 1)

        # ---- right: detail tile -----------------------------------------------------
        self.detail_tile = Tile(theme.TILE, 24)
        self.detail_tile.setMinimumWidth(300); self.detail_tile.setMaximumWidth(400)
        self.artwork = _ArtworkView(theme.ART_COLORS[5], 16)
        self.artwork.setFixedSize(96, 96)
        self.artwork_label = self.artwork
        self.selected_source_label = small_label(tr("SELECTED"))
        self.selected_heading = TwoLineHeading(tr("No track selected"), tr("Click a row"), 22)
        self.selected_title_label = self.selected_heading
        self.selected_artist_label = self.selected_heading
        self.tag_pills = [Pill("", height=22, px=11, variant="secondary", pad=9) for _ in range(3)]
        for t in self.tag_pills:
            t.setCursor(Qt.ArrowCursor)
            t.hide()
        text_col = QVBoxLayout()
        text_col.setSpacing(4)
        text_col.addWidget(self.selected_source_label)
        text_col.addWidget(self.selected_heading)
        text_col.addLayout(hbox(*self.tag_pills, None, spacing=6))

        self.genre_field = QLineEdit()
        self.genre_field.setFixedHeight(32)
        self.genre_field.setStyleSheet(
            f"QLineEdit{{background:{theme.PAPER}; border:none; border-radius:16px; padding:0 14px; font-size:14px; font-weight:500;}}")
        self.genre_field.editingFinished.connect(self._on_genre_edited)
        self.stars = _Stars(self._on_rating_clicked)

        self.preview_button = Pill(tr("Preview in phones"), height=38, px=13, variant="primary", pad=16)
        self.add_to_playlist_button = Pill(tr("Add to playlist"), height=38, px=13, variant="secondary", pad=16)
        self.preview_button.clicked.connect(self._on_preview_clicked)
        self.add_to_playlist_button.clicked.connect(self._on_add_to_playlist_clicked)

        self.portability_note = label("", 12, 500, theme.MUTE)
        self.portability_note.setWordWrap(True)

        dt = self._detail_layout = QVBoxLayout(self.detail_tile)
        dt.setContentsMargins(16, 16, 20, 16)
        dt.setSpacing(12)
        dt.addLayout(hbox(self.artwork, text_col, spacing=14))
        self._genre_label = small_label(tr("GENRE"))
        dt.addLayout(hbox(self._genre_label, self.genre_field, self.stars, spacing=10))
        dt.addLayout(hbox(self.preview_button, self.add_to_playlist_button, None, spacing=8))
        dt.addWidget(self.portability_note)
        dt.addStretch(1)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        layout.addWidget(self.sidebar_tile)
        layout.addWidget(self.list_tile, 1)
        layout.addWidget(self.detail_tile)

    # ---- geometry -----------------------------------------------------
    SIDEBAR_NARROW = 190

    def _sidebar_width(self, full: bool) -> int:
        """190 px (240 when full), or what the widest row of text needs so a long Japanese label
        is not cut off, up to 290."""
        need = 0
        for i in range(self._sidebar_layout.count()):
            row = self._sidebar_layout.itemAt(i).widget()
            lab = getattr(row, "text_label", None)
            if lab is not None:
                need = max(need, lab.fontMetrics().horizontalAdvance(lab.text()) + 20 + 24 + 36)  # row + tile margins + meta
        return min(290, max(240 if full else self.SIDEBAR_NARROW, need))

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        # design widths (240 | 1fr | 400) at full size, narrower on smaller screens
        w = self.width()
        full = w >= 1700
        self.sidebar_tile.setFixedWidth(self._sidebar_width(full))
        self.detail_tile.setFixedWidth(400 if full else max(300, int(w * 0.24)))
        # short library: the detail panel sheds rows instead of piling them on top of each
        # other - first the 96px artwork and the note, then the tag chips and a smaller
        # heading, then the genre / rating row (the buttons always stay)
        h = self.height()
        tall = h >= 250
        self.artwork.setVisible(tall)
        self.portability_note.setVisible(tall)
        compact, tiny = h < 215, h < 175
        if (compact, tiny) != getattr(self, "_detail_state", (False, False)):
            # only touch the layout when the state changes: re-applying sizes on every resize
            # invalidates the layout and nudges the library splitter
            self._detail_state = (compact, tiny)
            self._detail_compact = compact
            self.selected_heading.set_px(16 if compact else 22)
            for pill in self.tag_pills:
                pill.setVisible(not compact and bool(pill.text()))
            for wdg in (self._genre_label, self.genre_field, self.stars):
                wdg.setVisible(not tiny)
            self._detail_layout.setSpacing(6 if compact else 12)
            self._detail_layout.setContentsMargins(16, 10 if compact else 16, 20, 10 if compact else 16)
        self._fit_columns()
        # the tiles' new widths only reach the table after this layout pass
        QTimer.singleShot(0, self._fit_columns)

    # dropped one by one (in this order) when the list is too narrow for every column, so the
    # rest never squeeze into each other (4-deck layout on a small screen)
    _HIDE_WHEN_NARROW = ("genre", "source", "rating", "added_at", "album")
    _MIN_PX_PER_FR = 90

    def _fit_columns(self):
        avail = self.table.viewport().width()
        header = self.table.horizontalHeader()
        hidden: set[str] = set()

        def layout():
            cols = [c for c in COLUMNS if c[0] not in hidden]
            fixed = sum(w for _k, _h, w in cols if isinstance(w, int))
            frs = sum(w for _k, _h, w in cols if isinstance(w, float))
            return frs, max(0, avail - fixed - COLUMN_GAP * len(cols))

        frs, free = layout()
        for key in self._HIDE_WHEN_NARROW:
            if free >= frs * self._MIN_PX_PER_FR:
                break
            if key == self._sort_key:
                continue                     # the column the list is sorted by stays visible
            hidden.add(key)
            frs, free = layout()
        for i, (k, _h, w) in enumerate(COLUMNS):
            header.setSectionHidden(i, k in hidden)
            if k in hidden:
                continue
            width = w if isinstance(w, int) else int(free * w / frs)
            header.resizeSection(i, width + COLUMN_GAP)

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        self._fit_columns()

    # ---- data population -----------------------------------------------------
    def set_tracks(self, tracks: list[Track], sources: Sequence[str] | None = None,
                   paths: Sequence[str] | None = None):
        """Show `tracks` (in the caller's base order - for a playlist, the playlist order),
        arranged by the current sort state (default: album, disc, track, title). `sources` /
        `paths` are parallel to `tracks`; any sequence works (`paths` may build its strings
        on demand - only the rows on screen ask)."""
        self._base = (list(tracks), list(sources) if isinstance(sources, list) else (sources or []),
                      list(paths) if isinstance(paths, list) else (paths or []))
        self._present()

    def _ordered_rows(self) -> list[int]:
        tracks = self._base[0]
        if not self._sort_key and (self._selected_playlist_id is not None or self.is_history_view()):
            return list(range(len(tracks)))              # playlist / history order = the caller's order
        return sort_order(tracks, self._sort_key, self._sort_desc)

    def _present(self):
        base_tracks, base_sources, base_paths = self._base
        perm = self._ordered_rows()
        tracks = [base_tracks[i] for i in perm]
        sources = _Permuted(base_sources, perm) if len(base_sources) == len(base_tracks) else base_sources
        paths = _Permuted(base_paths, perm) if len(base_paths) == len(base_tracks) else base_paths
        sel = self.table.selectionModel()
        keep_rows = [(t.id, t.rel_path) for t in self.selected_tracks()]
        cur = self.model.track_at(self.table.currentIndex().row())
        keep_current = (cur.id, cur.rel_path) if cur is not None else None
        reset = self.model.set_tracks(tracks, sources, paths)
        if reset and (keep_rows or keep_current):
            # a new list (search / sort / playlist): keep the same tracks selected, and the
            # browse cursor where it was, so a controller LOAD or the next encoder step
            # still acts on what the user was looking at
            index_of = {(t.id, t.rel_path): i for i, t in enumerate(tracks)}
            keep_selection = QItemSelection()
            for key in keep_rows:
                if key in index_of:
                    row = index_of[key]
                    keep_selection.select(self.model.index(row, 0), self.model.index(row, len(COLUMNS) - 1))
            if not keep_selection.isEmpty():
                sel.select(keep_selection, QItemSelectionModel.Select | QItemSelectionModel.Rows)
            if keep_current in index_of:
                sel.setCurrentIndex(self.model.index(index_of[keep_current], 2), QItemSelectionModel.NoUpdate)
        if self._selected_track is not None:
            key = (self._selected_track.id, self._selected_track.rel_path)
            row = self.model.row_of(*key)
            if row is not None:
                self._selected_track = tracks[row]
        self._update_heading()
        self._fit_columns()

    # ---- sorting (header clicks) -----------------------------------------------------
    @property
    def sort_state(self) -> tuple[str, bool]:
        return self._sort_key, self._sort_desc

    def set_sort(self, key: str, descending: bool = False):
        """Restore a saved sort (no signal). Unknown keys fall back to the default order."""
        self._sort_key = key if key in SORT_KEYS and key in SORTABLE else ""
        self._sort_desc = bool(descending) and bool(self._sort_key)
        if self._selected_playlist_id is None:
            self._collection_sort = (self._sort_key, self._sort_desc)
        self._present()

    def _on_header_clicked(self, section: int):
        key = COLUMNS[section][0]
        if key == "index":                       # "#": back to the default / playlist order
            new = ("", False)
        elif key in SORTABLE:
            first = key in DESCENDING_FIRST      # e.g. ADDED: newest first
            if key != self._sort_key:
                new = (key, first)
            elif self._sort_desc == first:
                new = (key, not first)
            elif self._selected_playlist_id is not None:
                new = ("", False)                # 3rd click in a playlist: back to playlist order
            else:
                new = (key, first)
        else:
            return
        if new == (self._sort_key, self._sort_desc):
            return
        self._sort_key, self._sort_desc = new
        self._present()
        if self._selected_playlist_id is None and not self.is_history_view():   # only the collection's sort is remembered
            self._collection_sort = new
            self.sort_state_changed.emit(*new)
        else:
            self.view_order_changed.emit()

    # ---- playlist reordering -----------------------------------------------------------
    def current_playlist_id(self):
        return self._selected_playlist_id

    def reorder_enabled(self) -> bool:
        """Rows can be moved only while a playlist is shown in its own order, unfiltered."""
        return (self._selected_playlist_id is not None and not self._sort_key
                and not self.search_box.text().strip())

    def reorder_blocked_reason(self) -> str | None:
        """Why rows can't be moved right now (shown when a reorder drag is refused)."""
        if self._selected_playlist_id is None:
            return None
        if self.search_box.text().strip():
            return tr("Clear the search to change the playlist order.")
        if self._sort_key:
            return tr("The list is sorted by a column. Click # to go back to the playlist order, then drag.")
        return None

    def _reorder_rows(self, rows: list[int], insert_before: int):
        """Move the displayed `rows` so they sit before row `insert_before` (internal drag)."""
        if not self.reorder_enabled():
            return
        n = len(self._base[0])
        snap = self.model.drag_tracks
        if snap and snap != self.model.tracks:       # refreshed between drag start and drop
            now = {(t.id, t.rel_path): i for i, t in enumerate(self.model.tracks)}
            rows = [now[(snap[r].id, snap[r].rel_path)] for r in rows
                    if 0 <= r < len(snap) and (snap[r].id, snap[r].rel_path) in now]
            if not rows:
                return
        order = move_rows(list(range(n)), rows, insert_before)
        self._apply_playlist_order(order, [r for r in rows if 0 <= r < n])

    def move_selected(self, delta: int):
        """Move the selected rows one step up (-1) / down (+1) in the playlist (Alt+Up/Down,
        context menu)."""
        if not self.reorder_enabled():
            return
        rows = self.selected_rows()
        if not rows:
            cur = self.table.currentIndex().row()
            rows = [cur] if cur >= 0 else []
        if not rows:
            return
        n = len(self._base[0])
        order, _new_rows = shift_rows(list(range(n)), rows, delta)
        self._apply_playlist_order(order, rows)

    def _apply_playlist_order(self, order: list[int], moved_rows: list[int]):
        """`order[i]` = old row now shown at row i. Updates the list, keeps the moved rows
        selected and reports the new order for persisting."""
        if order == list(range(len(order))):
            return
        tracks, sources, paths = self._base
        moved_keys = [(tracks[r].id, tracks[r].rel_path) for r in moved_rows if 0 <= r < len(tracks)]
        self._base = ([tracks[i] for i in order],
                      _Permuted(sources, order) if len(sources) == len(tracks) else sources,
                      _Permuted(paths, order) if len(paths) == len(tracks) else paths)
        self.table.selectionModel().clearSelection()
        self._present()
        index_of = {(t.id, t.rel_path): i for i, t in enumerate(self.model.tracks)}
        sel = self.table.selectionModel()
        for key in moved_keys:
            if key in index_of:
                sel.select(self.model.index(index_of[key], 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
        if moved_keys and moved_keys[0] in index_of:
            sel.setCurrentIndex(self.model.index(index_of[moved_keys[0]], 2), QItemSelectionModel.NoUpdate)
        if self._selected_playlist_id is not None:
            self.playlist_order_changed.emit(self._selected_playlist_id, list(self.model.tracks))

    def _emit_export_setlist(self):
        if self._selected_playlist_id is not None:
            self.export_setlist_requested.emit(self._selected_playlist_id)

    def dragged_track(self, row: int) -> Track | None:
        """The track a drag row number referred to when the drag started (the list may have
        been refreshed / re-sorted since); the current row's track if no drag was recorded."""
        snap = self.model.drag_tracks
        if snap:
            return snap[row] if 0 <= row < len(snap) else None
        return self.model.track_at(row)

    def _on_tracks_dropped(self, rows: list[int], playlist_id):
        tracks = [t for t in (self.dragged_track(r) for r in dict.fromkeys(rows)) if t is not None]
        if tracks:
            self.tracks_dropped_on_playlist.emit(tracks, playlist_id)

    def set_loaded_tracks(self, loaded: dict[tuple, tuple[str, str]]):
        if loaded != self.model.loaded:
            self.model.loaded = loaded
            self.table.viewport().update()

    def _update_heading(self):
        if self._sort_key:
            header = tr(next((h for k, h, _w in COLUMNS if k == self._sort_key), "TITLE"))
            if i18n.language() == "en":
                header = header.title()
            order = f"{header} {'↓' if self._sort_desc else '↑'}"
        else:
            order = tr("Playlist order") if self._selected_playlist_id is not None else tr("Album order")
        n = len(self.model.tracks)
        self.heading.set_lines(self._list_title, trn("{n} track · {order}", "{n} tracks · {order}", n, order=order))
        self.model.sort_key = self._sort_key
        self.model.sort_desc = self._sort_desc
        self.model.headerDataChanged.emit(Qt.Horizontal, 0, len(COLUMNS) - 1)
        self.export_setlist_button.setVisible(self._selected_playlist_id is not None)

    def set_sidebar(self, sources: list[tuple[str, str]], playlists: list, history: list[tuple[str, str]]):
        self._playlists = playlists
        # the same rows as last time (the usual case for the refreshes after a track load or while
        # a job runs): nothing to rebuild
        stamp = (tuple(sources), tuple((p.id, p.name, len(p.track_ids), getattr(p, "origin", "deck"))
                                       for p in playlists), tuple(history),
                 i18n.language(), theme.INK, theme.PAPER)
        if stamp == self._sidebar_stamp and self._sidebar_rows and self._selected_key in self._sidebar_rows:
            for k, r in self._sidebar_rows.items():
                if r.selected != (k == self._selected_key):
                    r.set_selected(k == self._selected_key)
            return
        self._sidebar_stamp = stamp
        while self._sidebar_layout.count():
            item = self._sidebar_layout.takeAt(0)
            if item.widget():
                dispose(item.widget())
        self._sidebar_rows = {}

        def header(text):
            lbl = small_label(text)
            lbl.setContentsMargins(10, 10, 10, 4)
            self._sidebar_layout.addWidget(lbl)

        def row(key, text, meta, pid, muted=False, context=None, on_drop=None, on_deck_drop=None):
            r = _SidebarRow(text, meta, lambda k=key, p=pid, t=text: self._select_sidebar(k, p, t),
                            context, muted=muted, on_drop=on_drop, on_deck_drop=on_deck_drop)
            self._sidebar_rows[key] = r
            self._sidebar_layout.addWidget(r)

        header(tr("SOURCES"))
        for i, (text, meta) in enumerate(sources):
            row(f"source:{i}", text, meta, None)
        self._sidebar_layout.addWidget(_SidebarRow(tr("+ Add folder…"), "", self._on_scan_clicked, muted=True))
        self._sidebar_layout.addWidget(_SidebarRow(tr("+ Import Music app…"), "", self._on_itunes_clicked, muted=True))
        def playlist_row(p, player: bool):
            row(f"playlist:{p.id}", p.name, str(len(p.track_ids)), p.id,
                context=lambda pos, pid=p.id, name=p.name: self._playlist_context(pid, name, pos, player),
                on_drop=lambda rows, pid=p.id: self._on_tracks_dropped(rows, pid),
                on_deck_drop=lambda deck_id, pid=p.id: self.deck_dropped_on_playlist.emit(deck_id, pid))

        header(tr("PLAYLISTS"))
        from_player = [p for p in playlists if getattr(p, "origin", "deck") == "player"]
        for p in playlists:
            if getattr(p, "origin", "deck") != "player":
                playlist_row(p, False)
        self._sidebar_layout.addWidget(_SidebarRow(tr("+ New playlist"), "", self._on_new_playlist_clicked, muted=True))
        if from_player:
            # moum player's playlists: it sends them again whole, so they are not edited here
            header(tr("FROM MOUM PLAYER"))
            for p in from_player:
                playlist_row(p, True)
        if history:
            header(tr("HISTORY"))
            for i, (text, meta) in enumerate(history):
                row(f"history:{i}", text, meta, None)
        self._sidebar_layout.addStretch(1)
        if self._selected_key not in self._sidebar_rows:
            self._selected_key = "source:0"
            self._selected_playlist_id = None
            self._list_title = tr("Collection")
            self._update_heading()
        elif self._list_title != self._sidebar_rows[self._selected_key].name:
            self._list_title = self._sidebar_rows[self._selected_key].name     # e.g. after a language switch
            self._update_heading()
        for k, r in self._sidebar_rows.items():
            r.set_selected(k == self._selected_key)

    def _remove_key_pressed(self) -> bool:
        if self._selected_playlist_id is None or not self.selected_tracks():
            return False
        self.remove_selected_from_playlist()
        return True

    def is_history_view(self) -> bool:
        """The HISTORY list is shown (recently played, newest first)."""
        return str(self._selected_key).startswith("history:")

    def remove_selected_from_playlist(self, tracks: list | None = None):
        """Take the selected tracks out of the playlist being shown (Del / context menu).
        The tracks stay in the library."""
        if self._selected_playlist_id is None:
            return
        tracks = tracks if tracks is not None else self.selected_tracks()
        if tracks:
            self.remove_from_playlist_requested.emit(self._selected_playlist_id, list(tracks))

    def _select_sidebar(self, key, playlist_id, text: str):
        was_list = self._selected_playlist_id is not None or self.is_history_view()
        self._selected_key = key
        if playlist_id is not None or str(key).startswith("history:"):
            # a playlist opens in its own order (reorderable); the collection's sort is kept
            if not was_list:
                self._collection_sort = (self._sort_key, self._sort_desc)
            self._sort_key, self._sort_desc = "", False
        elif was_list:
            self._sort_key, self._sort_desc = self._collection_sort
        self._selected_playlist_id = playlist_id
        for k, r in self._sidebar_rows.items():
            r.set_selected(k == key)
        self._list_title = text
        self._update_heading()
        self.playlist_selected.emit(playlist_id)

    def show_selected_track(self, track: Track | None, source_label: str = "", art_path: str | None = None):
        self._selected_track = track
        self._selected_source, self._selected_art = source_label, art_path
        self.artwork.set_path(art_path)
        if track is None:
            self.selected_heading.set_lines(tr("No track selected"), tr("Click a row"))
            self.selected_source_label.setText(tr("SELECTED"))
            self.stars.set_rating(0)
            for t in self.tag_pills:
                t.hide()
            return
        self.selected_source_label.setText(
            tr("SELECTED · {src}", src=source_label).upper() if source_label else tr("SELECTED"))
        self.selected_heading.set_lines(track.title or tr("(untitled)"), track.artist or " ")
        self.genre_field.setText(track.genre)
        self.stars.set_rating(int(track.rating or 0))
        self.artwork.color = art_color_for(track)
        self.artwork.set_path(art_path)
        tags = [f"{track.bpm:.2f} BPM" if track.bpm else "-- BPM", track.musical_key or "--",
                _format_duration(track.duration_sec)]
        for pill, text in zip(self.tag_pills, tags):
            pill.setText(text)
            pill.updateGeometry()
            pill.setVisible(not self._detail_compact)
        where = tr("the USB drive") if source_label and source_label.upper().startswith("USB") else tr("this computer")
        self.portability_note.setText(tr("Cues, loops, grid and playlists for this track are saved on {where}.", where=where))

    def height_for_rows(self, n: int) -> int:
        """This widget's height that shows `n` full rows in the track list (as laid out now)."""
        view = self.table.viewport().height()
        chrome = (self.height() - view) if self.height() > 0 and view > 0 else 80
        row = self.table.verticalHeader().defaultSectionSize()
        return chrome + n * row

    def set_short(self, short: bool):
        """Short window (1366x768 laptops): a smaller heading row and margins so the list
        keeps more rows. Nothing is hidden."""
        if short == self._short:
            return
        self._short = short
        self._list_layout.setContentsMargins(20, 8 if short else 16, 20, 4 if short else 8)
        self._list_layout.setSpacing(6 if short else 8)
        self.heading.set_px(16 if short else 20)
        self.search_box.setFixedHeight(32 if short else 38)
        self.search_box.setStyleSheet(
            f"QLineEdit{{background:{theme.GROUND}; border:none; border-radius:{16 if short else 19}px; "
            f"padding:0 16px; font-size:13px;}}")

    def set_full_view(self, on: bool):
        """Library view on / off: the pill shows the way back, the rows get a little taller."""
        self.full_view = on
        self.view_button.setText(tr("BACK") if on else tr("FULL"))
        self.view_button.set_active(on)
        self.table.verticalHeader().setDefaultSectionSize(ROW_H_FULL if on else ROW_H)
        self.view_button.updateGeometry()

    def retranslate(self):
        """Language switched: texts that are made at run time (the generic re-translation
        in ui/i18n.py handles the labels and buttons built from tr())."""
        self.search_box.setPlaceholderText(tr("Search title, artist, genre, key"))
        self._update_heading()
        self.show_selected_track(self._selected_track, self._selected_source, self._selected_art)

    # ---- event handlers -----------------------------------------------------
    # ---- controller browsing -----------------------------------------------------
    def move_selection(self, delta: int):
        """Browse knob: move the selected row by `delta` (clamped), keep it visible and
        show it in the detail panel."""
        n = self.model.rowCount()
        if n == 0 or delta == 0:
            return
        current = self.table.currentIndex().row()
        row = 0 if current < 0 else max(0, min(n - 1, current + delta))
        index = self.model.index(row, 2)
        self.table.setCurrentIndex(index)
        self.table.selectRow(row)
        self.table.scrollTo(index)
        self._on_row_clicked(index)

    # ---- background job gauge --------------------------------------------------------
    def show_progress(self, text: str, done: int, total: int, cancellable: bool = True):
        self.progress_label.setText(text)
        self.progress_bar.set_progress(done, total)
        self.progress_cancel.setVisible(cancellable)
        self.progress_row.show()

    def hide_progress(self):
        self.progress_row.hide()

    def update_track_fields(self, track_id: int, rel_path: str, **fields):
        """Patch a visible row in place (e.g. BPM/key after background analysis) without
        resetting the model, so scroll position and selection survive."""
        row = self.model.row_of(track_id, rel_path)
        if row is None:
            return
        t = self.model.tracks[row]
        for k, v in fields.items():
            setattr(t, k, v)
        self.model.row_changed(row)
        if self._selected_track is t:
            self.show_selected_track(t, self.model.sources[row] if row < len(self.model.sources) else "",
                                     self.model.path_at(row))

    def selected_rows(self) -> list[int]:
        """Selected row numbers, ascending. Read from the selection's ranges: asking Qt for
        every selected index (rows x columns objects) takes seconds after Ctrl+A on a big list."""
        rows: set[int] = set()
        for rng in self.table.selectionModel().selection():
            rows.update(range(rng.top(), rng.bottom() + 1))
        return sorted(rows)

    def selected_tracks(self) -> list[Track]:
        return [t for t in (self.model.track_at(r) for r in self.selected_rows()) if t is not None]

    def selected_track(self) -> Track | None:
        row = self.table.currentIndex().row()
        return self.model.track_at(row) if row >= 0 else self._selected_track

    def _on_row_double_clicked(self, index: QModelIndex):
        track = self.model.track_at(index.row())
        if track and self.deck_ids:
            self.load_to_deck_requested.emit(track, self.deck_ids[0])

    def _on_row_clicked(self, index: QModelIndex):
        track = self.model.track_at(index.row()) if index.isValid() else None
        if track and track is not self._selected_track:
            src = self.model.sources[index.row()] if index.row() < len(self.model.sources) else ""
            self.show_selected_track(track, src, self.model.path_at(index.row()))

    def _on_table_context_menu(self, pos):
        index = self.table.indexAt(pos)
        track = self.model.track_at(index.row()) if index.isValid() else None
        if track is None:
            return
        if not self.table.selectionModel().isRowSelected(index.row(), QModelIndex()):
            self.table.selectRow(index.row())
        menu = QMenu(self)
        for deck_id in self.visible_deck_ids:
            action = menu.addAction(tr("Load to deck {letter}", letter=theme.DECK_LETTERS[deck_id]))
            action.triggered.connect(lambda _c=False, d=deck_id, t=track: self.load_to_deck_requested.emit(t, d))
        menu.addSeparator()
        prev = menu.addAction(tr("Preview in phones"))
        prev.triggered.connect(lambda _c=False, t=track: self.preview_requested.emit(t))
        if self._selected_playlist_id is not None:
            menu.addSeparator()
            if self.reorder_enabled():
                up = menu.addAction(tr("Move up") + "\tAlt+Up")
                up.triggered.connect(lambda _c=False: self.move_selected(-1))
                down = menu.addAction(tr("Move down") + "\tAlt+Down")
                down.triggered.connect(lambda _c=False: self.move_selected(1))
            else:
                hint = menu.addAction(tr("Reorder: clear search / click # for playlist order"))
                hint.setEnabled(False)
            chosen = self.selected_tracks() or [track]
            rm_text = (tr("Remove from playlist") if len(chosen) == 1
                       else tr("Remove from playlist ({n})", n=len(chosen)))
            rm = menu.addAction(rm_text + "\tDel")
            rm.triggered.connect(lambda _c=False, ts=chosen: self.remove_selected_from_playlist(ts))
        menu.addSeparator()
        selected = self.selected_tracks() or [track]
        label_text = tr("Analyze selected") if len(selected) == 1 else tr("Analyze selected ({n})", n=len(selected))
        an = menu.addAction(label_text)
        an.triggered.connect(lambda _c=False, ts=selected: self.analyze_tracks_requested.emit(ts))
        an_all = menu.addAction(tr("Analyze all (unanalysed)"))
        an_all.triggered.connect(lambda _c=False: self.analyze_all_requested.emit())
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _on_scan_clicked(self):
        folder = QFileDialog.getExistingDirectory(self, tr("Select a folder to scan"))
        if folder:
            self.scan_folder_requested.emit(folder)

    def _on_itunes_clicked(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("Select iTunes/Music Library.xml"), filter="XML (*.xml)")
        if path:
            self.itunes_import_requested.emit(path)

    def _on_genre_edited(self):
        if self._selected_track and self.genre_field.text() != (self._selected_track.genre or ""):
            self.genre_edited.emit(self._selected_track, self.genre_field.text())

    def _on_rating_clicked(self, n: int):
        if not self._selected_track:
            return
        # Clicking the star that already represents the current rating clears it.
        new_rating = 0 if self._selected_track.rating == n else n
        self.stars.set_rating(new_rating)
        self.rating_changed.emit(self._selected_track, new_rating)

    def _on_preview_clicked(self):
        if self._selected_track:
            self.preview_requested.emit(self._selected_track)

    def _on_new_playlist_clicked(self):
        name, ok = QInputDialog.getText(self, tr("New playlist"), tr("Playlist name:"))
        if ok and name.strip():
            self.new_playlist_requested.emit(name.strip())

    def _on_add_to_playlist_clicked(self):
        if not self._selected_track:
            return
        menu = QMenu(self)
        for p in self._playlists:
            if getattr(p, "origin", "deck") == "player":
                continue                      # moum player's playlists are edited there
            action = menu.addAction(p.name)
            action.triggered.connect(lambda _checked=False, pid=p.id: self.add_to_playlist_requested.emit(self._selected_track, pid))
        if self._playlists:
            menu.addSeparator()
        new_action = menu.addAction(tr("New playlist..."))
        new_action.triggered.connect(self._on_add_to_new_playlist)
        menu.exec(self.add_to_playlist_button.mapToGlobal(self.add_to_playlist_button.rect().bottomLeft()))

    def _on_add_to_new_playlist(self):
        name, ok = QInputDialog.getText(self, tr("New playlist"), tr("Playlist name:"))
        if ok and name.strip() and self._selected_track:
            self.new_playlist_requested.emit(name.strip())
            # main_window creates the playlist synchronously (SQLite) before returning,
            # so self._playlists already includes it here.
            match = next((p for p in self._playlists if p.name == name.strip()), None)
            if match:
                self.add_to_playlist_requested.emit(self._selected_track, match.id)

    def _playlist_context(self, playlist_id, current_name: str, global_pos, player: bool = False):
        menu = QMenu(self)
        export_action = menu.addAction(tr("Export setlist image…"))
        menu.addSeparator()
        # moum player's playlist: it is sent again whole, so edit a deck copy instead
        rename_action = None if player else menu.addAction(tr("Rename..."))
        duplicate_action = menu.addAction(tr("Duplicate to edit")) if player else None
        delete_action = menu.addAction(tr("Delete"))
        chosen = self._exec_menu(menu, global_pos)
        if chosen is None:
            return
        if chosen is export_action:
            self.export_setlist_requested.emit(playlist_id)
        elif chosen is duplicate_action:
            self.duplicate_playlist_requested.emit(playlist_id)
        elif chosen is rename_action:
            name, ok = QInputDialog.getText(self, tr("Rename playlist"), tr("Playlist name:"), text=current_name)
            if ok and name.strip():
                self.rename_playlist_requested.emit(playlist_id, name.strip())
        elif chosen is delete_action:
            if self._confirm_delete_playlist(current_name, player):
                self.delete_playlist_requested.emit(playlist_id)

    def _exec_menu(self, menu, global_pos):
        """Show a right-click menu and return the chosen action (tests stand in for it)."""
        return menu.exec(global_pos)

    def _confirm_delete_playlist(self, name: str, player: bool) -> bool:
        """Ask before deleting. moum player's playlist comes back the next time moum player
        sends it, so say where to delete it for good (default: keep it)."""
        if player:
            text = tr('"{name}" comes from moum player. If you delete it here, it comes back the '
                      'next time moum player sends it - delete it in moum player to remove it for '
                      'good.\n\nDelete it here anyway? Tracks themselves are not deleted.', name=name)
            answer = QMessageBox.question(self, tr("Delete playlist"), text,
                                          QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        else:
            answer = QMessageBox.question(self, tr("Delete playlist"),
                                          tr("Delete this playlist? Tracks themselves are not deleted."))
        return answer == QMessageBox.Yes
