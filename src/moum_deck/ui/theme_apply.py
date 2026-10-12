"""Switch the palette while the app is running (Preferences > Appearance, Workspace >
Dark mode). `theme.apply()` rebinds the tokens; this module then re-colours what already
exists, without rebuilding the windows (so loaded tracks, wiring and state survive):

* every widget's stylesheet: the app stylesheet is regenerated, any other one has its
  palette hex colours swapped old -> new (`theme.color_map`);
* colours a widget stored in an attribute (Tile.color, Segment.groove, Dot.color, a QColor
  background, ...): swapped the same way;
* widgets with caches that depend on colour (waveform chunks, jog pixmaps) get a
  `theme_changed()` call to drop them; everything is then repainted.

Anything painted straight from `theme.X` needs nothing: it just reads the new value.
"""
from __future__ import annotations

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QWidget

from . import theme

_MAX_SEQ = 64   # attribute lists longer than this are data (beat grids, ...), not colour lists


def _recolor_value(value, mapping: dict[str, str], depth: int = 0):
    """`value` with palette colours swapped, or the very same object when nothing changed."""
    if isinstance(value, str):
        if len(value) == 7 and value[0] == "#":
            return mapping.get(value.lower(), value)
        return value
    if isinstance(value, QColor):
        new = mapping.get(value.name().lower())
        if new is None:
            return value
        out = QColor(new)
        out.setAlpha(value.alpha())
        return out
    if depth >= 2:
        return value
    if isinstance(value, (list, tuple)) and 0 < len(value) <= _MAX_SEQ:
        items = [_recolor_value(v, mapping, depth + 1) for v in value]
        if any(a is not b for a, b in zip(items, value)):
            return type(value)(items) if isinstance(value, list) else tuple(items)
        return value
    if isinstance(value, dict) and 0 < len(value) <= _MAX_SEQ:
        items = {k: _recolor_value(v, mapping, depth + 1) for k, v in value.items()}
        if any(items[k] is not value[k] for k in value):
            return items
    return value


def recolor_widget(widget: QWidget, mapping: dict[str, str], old_app_sheet: str):
    sheet = widget.styleSheet()
    if sheet:
        new = theme.STYLESHEET if sheet == old_app_sheet else theme.remap_text(sheet, mapping)
        if new != sheet:
            widget.setStyleSheet(new)
    attrs = getattr(widget, "__dict__", None)
    if attrs:
        for key, value in list(attrs.items()):
            if key.startswith("__"):
                continue
            new_value = _recolor_value(value, mapping)
            if new_value is not value:
                attrs[key] = new_value


def switch_theme(name: str) -> bool:
    """Make `name` the live palette and re-colour every existing widget. False when it
    already was the active one (nothing done)."""
    name = theme.normalize(name)
    old = theme.current_name()
    if name == old:
        return False
    mapping = theme.color_map(old, name)
    old_sheet = theme.STYLESHEET
    theme.apply(name)
    app = QApplication.instance()
    if app is None:
        return True
    # PySide6 6.9 (the version used on macOS 12) can hand back a stale wrapper of another
    # type (QWidgetItem) for a widget whose address was reused; such an entry has no widget
    # API at all, so skip it rather than abort the whole switch
    widgets = [w for w in app.allWidgets() if isinstance(w, QWidget)]
    if app.styleSheet():
        theme.apply_app_stylesheet()
    for w in widgets:
        recolor_widget(w, mapping, old_sheet)
    for w in widgets:
        hook = getattr(w, "theme_changed", None)
        if callable(hook):
            hook()
        # QWidget.update, not w.update(): item views (QListView, QTableView, QHeaderView)
        # also have update(QModelIndex), and PySide6 6.9 (the version used on macOS 12)
        # resolves a bare w.update() on them to that overload and raises TypeError
        QWidget.update(w)
    return True
