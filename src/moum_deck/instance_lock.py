"""`<app data>/moum_deck.lock`: held (QLockFile) for as long as moum deck runs.

Other programs - moum player - use it to tell whether moum deck is running before they write
to the local library or a USB store: QLockFile(path).tryLock(0) fails while we hold it (that
call must be followed by unlock() when it succeeds). A lock left behind by a crash is taken
over automatically (QLockFile finds the owning process gone). The lock is advisory - nothing
is refused while it is held; it is only the "moum deck is running" signal.

The holder calls setStaleLockTime(0): an age-based staleness check would let anyone take a lock
that a long-running moum deck simply still holds. Readers should do the same.
"""
from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, QTimer

logger = logging.getLogger(__name__)

LOCK_FILENAME = "moum_deck.lock"
# At start-up another program may hold the lock for a moment (moum player's tryLock probe):
# wait this long before giving up, then keep retrying in the background.
ACQUIRE_TIMEOUT_MS = 3000
RETRY_INTERVAL_MS = 5000


def lock_path() -> Path:
    """`<app data>/moum_deck.lock` (MOUM_DECK_APP_DATA_DIR is honoured by app_data_dir)."""
    from .library.paths import app_data_dir
    return app_data_dir() / LOCK_FILENAME


class InstanceLock(QObject):
    """Owns the lock file. acquire() tries once (with a short wait); if another holder keeps
    it (a second moum deck, or a probe that has not let go yet) a timer keeps trying so the
    lock is ours as soon as it is free."""

    def __init__(self, path: Path | str | None = None, parent=None,
                 retry_interval_ms: int = RETRY_INTERVAL_MS):
        super().__init__(parent)
        self.path = Path(path) if path is not None else lock_path()
        self._lock = QLockFile(str(self.path))
        self._lock.setStaleLockTime(0)
        self._retry = QTimer(self)
        self._retry.setInterval(retry_interval_ms)
        self._retry.timeout.connect(self._try_again)

    @property
    def held(self) -> bool:
        return self._lock.isLocked()

    def acquire(self, timeout_ms: int = ACQUIRE_TIMEOUT_MS) -> bool:
        if self._lock.isLocked():
            return True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("could not create %s: %s", self.path.parent.name, exc)
        if self._lock.tryLock(timeout_ms):
            return True
        logger.warning("could not take %s (%s); retrying in the background", self.path.name,
                       self._lock.error())
        self._retry.start()
        return False

    def _try_again(self):
        if self._lock.tryLock(0):
            self._retry.stop()
            logger.info("took %s", self.path.name)

    def release(self):
        self._retry.stop()
        if self._lock.isLocked():
            self._lock.unlock()


def is_running(path: Path | str | None = None) -> bool:
    """What moum player does: True when another process holds the lock (moum deck is
    running). Must not be called from the process that holds it."""
    probe = QLockFile(str(Path(path) if path is not None else lock_path()))
    probe.setStaleLockTime(0)
    if probe.tryLock(0):
        probe.unlock()
        return False
    return True
