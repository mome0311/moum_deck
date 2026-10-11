"""Rate-limited error logging for the controller I/O threads: one bad event must never
kill a driver thread, but a broken mapping can fail on every report (hundreds a second),
so repeats are throttled instead of flooding the log."""
from __future__ import annotations

import logging
import time

log = logging.getLogger("moum_deck.controllers")


class RateLimitedLog:
    def __init__(self, interval_sec: float = 5.0):
        self.interval_sec = interval_sec
        self._last = float("-inf")
        self.count = 0   # total errors seen (including the throttled ones)

    def error(self, what: str, exc: BaseException):
        self.count += 1
        now = time.monotonic()
        if now - self._last >= self.interval_sec:
            self._last = now
            log.error("%s failed (%d so far): %r", what, self.count, exc, exc_info=exc)
