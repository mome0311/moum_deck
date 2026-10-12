"""USB drive detection (F-16, error handling: notify + don't crash when a USB drive with
playing tracks is pulled, or an unreadable filesystem is inserted).

Uses `psutil.disk_partitions`, which works the same way on Windows and macOS, instead of
a platform-specific notification API - simple polling (see manager-style pattern in
controllers/manager.py) is enough to satisfy the acceptance bar (detect + notify), and
keeps this testable without a Windows/macOS-specific mock.
"""
from __future__ import annotations

import logging
import plistlib
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

import psutil

logger = logging.getLogger(__name__)

POLL_INTERVAL_SEC = 2.0


@dataclass
class RemovableVolume:
    mountpoint: str
    device: str
    fstype: str


def list_removable_volumes() -> list[RemovableVolume]:
    volumes = []
    parts = psutil.disk_partitions(all=False)
    for part in parts:
        if _is_removable(part):
            volumes.append(RemovableVolume(mountpoint=part.mountpoint, device=part.device, fstype=part.fstype))
    # a device node is reused by the next disk that is mounted: forget unmounted ones
    mounted = {(part.device, part.mountpoint) for part in parts}
    for key in list(_mac_disk_info_cache):
        if key not in mounted:
            _mac_disk_info_cache.pop(key, None)
    return volumes


def _is_removable(part) -> bool:  # noqa: ANN001 - psutil sdiskpart namedtuple
    opts = part.opts or ""
    if sys.platform == "win32":
        # psutil surfaces the Windows drive type via `opts` containing "removable" for
        # DRIVE_REMOVABLE; fixed internal drives do not carry that flag.
        return "removable" in opts.lower()
    if sys.platform == "darwin":
        # macOS: removable/external volumes mount under /Volumes (the boot volume is "/").
        # So do mounted disk images (.dmg installers), network shares and other internal
        # APFS volumes, which are not drives the user plugged in: a read-only installer
        # .dmg was picked up as a "USB drive" and reported as unreadable on every start.
        if not part.mountpoint.startswith("/Volumes/"):
            return False
        if (part.fstype or "").lower() in _MAC_NETWORK_FSTYPES or not (part.device or "").startswith("/dev/"):
            return False
        info = _mac_disk_info(part.device, part.mountpoint)
        if info is None:
            return True     # diskutil unavailable: keep the plain /Volumes rule
        return mac_disk_is_external(info)
    return False


# Network file systems mount under /Volumes too but are never a plugged-in drive.
_MAC_NETWORK_FSTYPES = {"smbfs", "afpfs", "nfs", "webdav", "ftp", "cifs"}
_DISKUTIL_TIMEOUT_SEC = 5.0
# (device node, mount point) -> diskutil info, or None if diskutil could not answer
_mac_disk_info_cache: dict[tuple[str, str], dict | None] = {}


def mac_disk_is_external(info: dict) -> bool:
    # ★VERIFY: with a real USB stick / SD card / external SSD (only a .dmg was available).
    """True for a physical drive outside the Mac (USB stick, SD card, external SSD), from
    `diskutil info -plist` keys. Disk images report "Disk Image" as their bus and
    internal APFS volumes report Internal = true."""
    if str(info.get("BusProtocol", "")).lower() == "disk image":
        return False
    if info.get("VirtualOrPhysical") == "Virtual" and not info.get("RemovableMediaOrExternalDevice"):
        return False
    return bool(info.get("RemovableMediaOrExternalDevice")) or info.get("Internal") is False


def _mac_disk_info(device: str, mountpoint: str) -> dict | None:
    """`diskutil info -plist <device>` as a dict, cached while the volume stays mounted (the
    watcher polls every few seconds); None if diskutil cannot answer."""
    key = (device, mountpoint)
    if key in _mac_disk_info_cache:
        return _mac_disk_info_cache[key]
    info = None
    try:
        out = subprocess.run(["diskutil", "info", "-plist", device], capture_output=True,
                             timeout=_DISKUTIL_TIMEOUT_SEC, check=True).stdout
        info = plistlib.loads(out)
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ValueError) as exc:
        logger.warning("diskutil info failed for %s: %s", device, exc)
    _mac_disk_info_cache[key] = info
    return info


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
