"""The whole app starts against old / damaged persisted state (empty dir, v1 DB, corrupt DB,
corrupt settings, read-only settings) and tells the user instead of crashing."""
import json
import sqlite3

import pytest

from moum_deck.library import paths
from moum_deck.ui.main_window import MainWindow
from test_robust_library_open import make_v1_db


def _start(qtbot):
    w = MainWindow(defer_warnings=True)
    qtbot.addWidget(w)
    return w


def _stop(w):
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def test_empty_appdata(qtbot):
    w = _start(qtbot)
    assert w._deferred_warnings == []
    _stop(w)


def test_old_settings_and_old_db(qtbot):
    paths.settings_path().write_text(json.dumps({
        "controllers": [{"controller_id": "ddj400", "kind": "ddj400", "buffer_frames": 128}],
        "library_folders": ["C:/Music"], "waveform_zoom_beats": "many", "deck_count": "4",
        "sample_rate": None, "mystery": [1, 2]}), encoding="utf-8")
    make_v1_db(paths.local_library_db_path())
    w = _start(qtbot)
    assert len(w.library.browse().rows) == 3
    assert w._deferred_warnings == []
    _stop(w)


def test_corrupt_everything(qtbot):
    paths.settings_path().write_bytes(b'{"sample_rate": 48')
    paths.local_library_db_path().write_bytes(b"not a database" * 50)
    w = _start(qtbot)
    titles = [t for t, _ in w._deferred_warnings]
    assert "Library" in titles
    assert len(list(paths.app_data_dir().glob("local_library.db.corrupt-*"))) == 1
    assert len(list(paths.app_data_dir().glob("settings.json.corrupt-*"))) == 1
    _stop(w)


def test_locked_db_starts_in_memory(qtbot):
    from moum_deck.library.db import LibraryStore
    LibraryStore(paths.local_library_db_path()).close()
    blocker = sqlite3.connect(paths.local_library_db_path())
    blocker.execute("BEGIN EXCLUSIVE")
    try:
        w = _start(qtbot)
        assert w.library.stores["local"][0].in_memory
        assert any(t == "Library" for t, _ in w._deferred_warnings)
        _stop(w)
    finally:
        blocker.rollback()
        blocker.close()
