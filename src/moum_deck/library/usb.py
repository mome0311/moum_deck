"""USB drive detection (F-16, error handling: notify + don't crash when a USB drive with
playing tracks is pulled, or an unreadable filesystem is inserted).

Uses `psutil.disk_partitions`, which works the same way on Windows and macOS, instead of
a platform-specific notification API - simple polling (see manager-style pattern in
controllers/manager.py) is enough to satisfy the acceptance bar (detect + notify), and
keeps this testable without a Windows/macOS-specific mock.
"""
from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass

import psutil

POLL_INTERVAL_SEC = 2.0


@dataclass
class RemovableVolume:
    mountpoint: str
    device: str
    fstype: str


def list_removable_volumes() -> list[RemovableVolume]:
    volumes = []
    for part in psutil.disk_partitions(all=False):
        if _is_removable(part):
            volumes.append(RemovableVolume(mountpoint=part.mountpoint, device=part.device, fstype=part.fstype))
    return volumes


def _is_removable(part) -> bool:  # noqa: ANN001 - psutil sdiskpart namedtuple
    opts = part.opts or ""
    if sys.platform == "win32":
        # psutil surfaces the Windows drive type via `opts` containing "removable" for
        # DRIVE_REMOVABLE; fixed internal drives do not carry that flag.
        return "removable" in opts.lower()
    if sys.platform == "darwin":
        # macOS: removable/external volumes mount under /Volumes (the boot volume is "/").
        return part.mountpoint.startswith("/Volumes/")
    return False


class UsbWatcher:
    """Background poller that calls `on_change(added, removed)` with lists of
    RemovableVolume when the set of mounted removable volumes changes."""

    def __init__(self, on_change):
        self.on_change = on_change
        self._known: dict[str, RemovableVolume] = {}
        self._running = False
        self._thread: threading.Thread | None = None

    def start(self):
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="usb-watcher")
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=POLL_INTERVAL_SEC + 1.0)

    def _loop(self):
        while self._running:
            current = {v.mountpoint: v for v in list_removable_volumes()}
            added = [v for mp, v in current.items() if mp not in self._known]
            removed = [v for mp, v in self._known.items() if mp not in current]
            if added or removed:
                self._known = current
                self.on_change(added, removed)
            time.sleep(POLL_INTERVAL_SEC)
