"""Picks up changes another process (moum player) committed to the local library database.

Every few seconds a QTimer asks the store whether SQLite's `PRAGMA data_version` moved (a
single no-wait read on the GUI thread; our own writes never move it). A change is only
remembered at first; the reload itself - drop the in-memory track list, refill the list,
playlists and sidebar - waits until the window is idle, so it never lands in the middle
of a drag, an open menu or dialog, a typed edit, a track load or a library job.
"""
from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer

logger = logging.getLogger(__name__)

POLL_INTERVAL_MS = 3000


class ExternalChangeWatcher(QObject):
    """`poll()` -> True when the database changed behind our back; `is_idle()` -> True when a
    reload may run now; `apply()` does the reload. Kept free of MainWindow so it can be
    tested on its own."""

    def __init__(self, poll: Callable[[], bool], is_idle: Callable[[], bool], apply: Callable[[], None],
                 interval_ms: int = POLL_INTERVAL_MS, parent=None, after_tick: Callable[[], None] | None = None):
        """`after_tick`: called at the end of every tick that did not reload (it checks its own
        conditions) - follow-up work such as scanning a folder another app registered, which
        has to wait until a running library job has finished."""
        super().__init__(parent)
        self._poll = poll
        self._is_idle = is_idle
        self._apply = apply
        self._after_tick = after_tick
        self.pending = False
        self.timer = QTimer(self)
        self.timer.setInterval(interval_ms)
        self.timer.timeout.connect(self.tick)

    def start(self):
        self.timer.start()

    def stop(self):
        self.timer.stop()

    def tick(self):
        try:
            if self._poll():
                self.pending = True
            if self.pending and self._is_idle():
                self.pending = False
                self._apply()
            elif not self.pending and self._after_tick is not None:
                self._after_tick()
        except Exception:  # noqa: BLE001 - a background refresh must never take the window down
            logger.exception("external library change check failed")


_drag_depth = 0


class drag_in_progress:
    """Context manager around a blocking QDrag.exec(): while it runs, is_dragging() is True
    (timers keep firing inside the drag's own event loop)."""

    def __enter__(self):
        global _drag_depth
        _drag_depth += 1
        return self

    def __exit__(self, *exc):
        global _drag_depth
        _drag_depth = max(0, _drag_depth - 1)
        return False


def is_dragging() -> bool:
    return _drag_depth > 0
