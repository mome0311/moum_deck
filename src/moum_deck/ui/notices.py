"""The status bar's notices in four levels (UX audit P1-7).

Before, 55 places each wrote their own line with their own time (1.5 to 15 seconds), so an
error looked like "Dark mode" and the next light notice wrote over it before it was read.

- info  (お知らせ): grey, 4 s. "Loading...", "Dark mode".
- done  (完了):     green, 6 s. Something the user started has finished.
- warn  (注意):     amber, 12 s. Something did not work as asked, or wants a look.
- error (エラー):   red, 20 s. Something failed.

A warning or an error is not written over by a lighter notice: the lighter one waits and,
once the bar is free, shows for its own time counted from then (a 12 s warning that came
during a 20 s error is not used up by the error). Several waiting notices keep their order:
the highest level first, the newest first within a level. A click on the bar puts a
warning or an error away. A message written to the bar directly (bar.showMessage) is left
alone: this only manages what came through show().
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QTimer

from . import theme

LEVELS = ("info", "done", "warn", "error")
RANK = {name: i for i, name in enumerate(LEVELS)}
MAX_WAITING = 8              # notices waiting behind a warning / error
DURATION_MS = {"info": 4000, "done": 6000, "warn": 12000, "error": 20000}
_COLOR_TOKEN = {"info": None, "done": "LOOP_TEXT", "warn": "CAUTION_TEXT", "error": "METER_CLIP"}


def level_color(level: str) -> str | None:
    """The text colour of `level` in the active palette (None: the bar's own grey)."""
    token = _COLOR_TOKEN.get(level)
    return getattr(theme, token) if token else None


class Notices(QObject):
    def __init__(self, bar):
        super().__init__(bar)
        self._bar = bar
        self._current: tuple[str, str] | None = None      # (text, level) shown by us
        self._waiting: list[tuple[str, str, int]] = []       # lighter notices: (text, level, ms), oldest first
        self._writing = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._expire)
        bar.messageChanged.connect(self._on_bar_changed)
        bar.installEventFilter(self)

    # ---- public --------------------------------------------------------------------------
    @property
    def level(self) -> str | None:
        """The level of the notice on the bar now (None: nothing of ours)."""
        return self._current[1] if self._current else None

    def show(self, text: str, level: str = "info", ms: int | None = None) -> bool:
        """Put `text` on the bar at `level`. ms=None: the level's time; ms=0: until the next
        notice. Returns False when it waits behind a warning or an error."""
        if level not in RANK:
            level = "info"
        duration = DURATION_MS[level] if ms is None else ms
        if not text:
            if not self._holding():
                self.clear()
            return False
        if self._holding() and RANK[level] < RANK[self._current[1]]:
            self._waiting.append((text, level, duration))
            del self._waiting[:-MAX_WAITING]            # the oldest of a long queue is dropped
            return False
        self._waiting = []
        self._put(text, level, duration)
        return True

    def clear(self):
        self._timer.stop()
        self._current = None
        self._waiting = []
        self._writing = True
        try:
            self._bar.clearMessage()
        finally:
            self._writing = False
        self._paint(None)

    def recolor(self):
        """The palette changed: colour the notice on the bar again."""
        self._paint(self._current[1] if self._current else None)

    # ---- inside --------------------------------------------------------------------------
    def _holding(self) -> bool:
        return self._current is not None and RANK[self._current[1]] >= RANK["warn"]

    def _put(self, text: str, level: str, duration: int):
        self._writing = True
        try:
            self._bar.showMessage(text, 0)
        finally:
            self._writing = False
        self._current = (text, level)
        self._bar.setToolTip(text)            # a long line is cut on a narrow window
        self._paint(level)
        if duration:
            self._timer.start(duration)
        else:
            self._timer.stop()

    def _paint(self, level: str | None):
        color = level_color(level) if level else None
        self._bar.setStyleSheet(f"QStatusBar {{ color: {color}; }}" if color else "")

    def _expire(self):
        waiting = self._waiting
        self.clear()
        if waiting:
            # the highest level first, the newest first within a level (max keeps the last of a tie)
            text, level, ms = max(reversed(waiting), key=lambda n: RANK[n[1]])
            self._put(text, level, ms)

    def _on_bar_changed(self, text: str):
        if self._writing or self._current is None:
            return
        if text != self._current[0]:          # someone wrote to the bar directly
            self._timer.stop()
            self._current = None
            self._waiting = []
            self._paint(None)

    def eventFilter(self, obj, event):
        if obj is self._bar and event.type() == QEvent.MouseButtonPress and self._holding():
            self._expire()                    # put the warning / error away
            return True
        return False
