"""Portable, OS-appropriate storage locations (A_CONVENTIONS 0-c: no hardcoded absolute
paths, no username baked into anything we write to disk or docs)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR_NAME = "moum_deck"
USB_STORE_DIRNAME = ".moum_deck"
USB_DB_FILENAME = "library.db"
LOCAL_DB_FILENAME = "local_library.db"


def app_data_dir() -> Path:
    """OS-standard per-user app data directory, created if missing.

    `MOUM_DECK_APP_DATA_DIR` overrides this entirely when set - this exists after two
    separate incidents where an ad-hoc manual test script (run directly, not through
    pytest's autouse `_isolate_app_data_dir` fixture in tests/conftest.py) was pointed
    at this function with no override and ended up reading/writing the real
    installed app's settings.json and local_library.db (a real 659-track collection),
    once nearly silently and once causing a moum_deck.library.db.LibraryStore.delete_playlist(id)
    call to permanently delete a real playlist. Prefix any one-off manual verification
    script with `MOUM_DECK_APP_DATA_DIR=<temp dir>` to guarantee it cannot touch the
    real data, without having to remember to monkeypatch this function by hand."""
    override = os.environ.get("MOUM_DECK_APP_DATA_DIR")
    if override:
        path = Path(override)
        path.mkdir(parents=True, exist_ok=True)
        return path
    path = _default_app_data_dir()
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        # %APPDATA% missing / not writable (locked-down profile, full disk): keep the app
        # usable for this session from a temp folder instead of failing before the window opens
        import tempfile
        path = Path(tempfile.gettempdir()) / (APP_DIR_NAME + "_fallback")
        path.mkdir(parents=True, exist_ok=True)
    return path


def _default_app_data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / APP_DIR_NAME


def local_library_db_path() -> Path:
    return app_data_dir() / LOCAL_DB_FILENAME


def settings_path() -> Path:
    return app_data_dir() / "settings.json"


def usb_store_db_path(volume_root: Path) -> Path:
    """Where a USB drive's own portable library DB lives, relative to its own root -
    so the same path resolves correctly regardless of which drive letter/mount point
    the OS assigns it (F-16)."""
    return Path(volume_root) / USB_STORE_DIRNAME / USB_DB_FILENAME


def update_check_cache_path() -> Path:
    """The last GitHub release answer + its ETag (updater.check_for_update)."""
    return app_data_dir() / "update_check_cache.json"


def analysis_cache_dir() -> Path:
    path = app_data_dir() / "analysis_cache"
    path.mkdir(parents=True, exist_ok=True)
    return path
