"""M5: a folder scan writes in batches (one commit for many files, not two per file) and, while
another app holds the library file, never keeps the window's reads waiting behind its own wait."""
import sqlite3
import threading
import time

import numpy as np
import pytest
import soundfile as sf

from moum_deck.library import db as dbmod
from moum_deck.library import scanner
from moum_deck.library.db import LibraryStore
from moum_deck.library.scanner import scan_folder


def _wavs(folder, n):
    folder.mkdir(parents=True, exist_ok=True)
    sig = (0.1 * np.sin(np.arange(2205) / 5)).astype(np.float32)
    for i in range(n):
        sf.write(str(folder / f"track_{i:03d}.wav"), np.column_stack([sig, sig]), 22050)


def _commits(store):
    seen = []
    store._conn.set_trace_callback(lambda sql: seen.append(sql) if sql.strip().upper().startswith("COMMIT") else None)
    return seen


def test_a_scan_commits_once_per_batch_not_twice_per_file(tmp_path, monkeypatch):
    _wavs(tmp_path / "music", 120)
    store = LibraryStore(tmp_path / "lib.db", wal=True)
    monkeypatch.setattr(scanner, "SCAN_BATCH_SEC", 3600.0, raising=False)   # batches by count only
    commits = _commits(store)
    result = scan_folder(store, tmp_path / "music", store_root=None)
    store._conn.set_trace_callback(None)
    assert len(result.added_or_updated) == 120 and not result.failed
    assert len(store.all_tracks()) == 120
    assert len(commits) <= 4                     # 120 files / 50 a batch (+ the meta key), was 240
    assert len(store.get_scan_mtimes()) == 120
    store.close()


def test_the_window_can_read_while_the_scan_waits_for_a_locked_file(tmp_path):
    _wavs(tmp_path / "music", 8)
    db = tmp_path / "lib.db"
    store = LibraryStore(db, wal=True)
    blocker = sqlite3.connect(db)
    blocker.execute("BEGIN IMMEDIATE")           # another app is writing: the scan has to wait
    done = {}
    t = threading.Thread(target=lambda: done.setdefault("r", scan_folder(store, tmp_path / "music", store_root=None)))
    t.start()
    try:
        slowest = 0.0
        end = time.monotonic() + 2.0
        while time.monotonic() < end:
            started = time.monotonic()
            store.is_empty()                     # what the window does while browsing
            slowest = max(slowest, time.monotonic() - started)
            time.sleep(0.02)
        assert "r" not in done                   # the scan really was waiting
        assert slowest < 0.5                     # was the whole busy wait (5 s)
    finally:
        blocker.rollback()
        blocker.close()
    t.join(30)
    assert not t.is_alive()
    result = done["r"]
    assert len(result.added_or_updated) == 8 and not result.failed
    assert len(store.all_tracks()) == 8
    store.close()


def test_one_bad_track_does_not_cost_the_rest_of_its_batch(tmp_path, monkeypatch):
    _wavs(tmp_path / "music", 6)
    real = scanner._read_tags

    def read(path, *a, **k):
        track = real(path, *a, **k)
        if path.name == "track_003.wav":
            track.title = object()               # a value SQLite cannot store
        return track
    monkeypatch.setattr(scanner, "_read_tags", read)
    store = LibraryStore(tmp_path / "lib.db")
    result = scan_folder(store, tmp_path / "music", store_root=None)
    assert [p.name for p, _e in result.failed] == ["track_003.wav"]
    assert len(result.added_or_updated) == 5
    assert sorted(t.title for t in store.all_tracks()) == [f"track_{i:03d}" for i in (0, 1, 2, 4, 5)]
    assert "track_003" not in " ".join(store.get_scan_mtimes())    # read again next time
    store.close()


def test_a_cancelled_scan_keeps_what_it_read(tmp_path):
    _wavs(tmp_path / "music", 10)
    store = LibraryStore(tmp_path / "lib.db")
    seen = []
    result = scan_folder(store, tmp_path / "music", store_root=None,
                         progress=lambda d, n, name: seen.append(d), should_cancel=lambda: len(seen) > 3)
    assert result.cancelled
    assert len(store.all_tracks()) == 3 == len(result.added_or_updated)
    store.close()


def test_a_long_lock_leaves_the_rest_of_the_scan_for_next_time(tmp_path, monkeypatch):
    """After one batch could not wait the lock out, the scan stops waiting: the files left are
    deferred to the next scan (not one more 60 s wait per batch)."""
    monkeypatch.setattr(dbmod, "SCAN_WRITE_GIVE_UP_SEC", 0.3, raising=False)
    monkeypatch.setattr(scanner, "SCAN_BATCH_FILES", 2, raising=False)
    monkeypatch.setattr(scanner, "SCAN_BATCH_SEC", 3600.0, raising=False)
    _wavs(tmp_path / "music", 10)
    db = tmp_path / "lib.db"
    store = LibraryStore(db, wal=True)
    blocker = sqlite3.connect(db)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        result = scan_folder(store, tmp_path / "music", store_root=None)
        assert time.monotonic() - started < 2.0             # one give-up, not five
    finally:
        blocker.rollback()
        blocker.close()
    assert len(result.deferred) == 10 and not result.failed and not result.added_or_updated
    assert not result.cancelled
    assert store.is_empty() and store.get_scan_mtimes() == {}
    again = scan_folder(store, tmp_path / "music", store_root=None)      # the next scan reads them
    assert len(again.added_or_updated) == 10 and not again.deferred
    store.close()


def test_cancel_takes_effect_while_the_scan_waits_for_a_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(scanner, "SCAN_BATCH_SEC", 3600.0, raising=False)
    _wavs(tmp_path / "music", 4)
    db = tmp_path / "lib.db"
    store = LibraryStore(db, wal=True)
    blocker = sqlite3.connect(db)
    blocker.execute("BEGIN IMMEDIATE")
    cancel = threading.Event()
    done = {}
    t = threading.Thread(target=lambda: done.setdefault("r", scan_folder(
        store, tmp_path / "music", store_root=None, should_cancel=cancel.is_set)))
    try:
        t.start()
        time.sleep(0.8)                                     # all read, waiting for the lock
        assert "r" not in done
        pressed = time.monotonic()
        cancel.set()
        t.join(5)
        assert not t.is_alive() and time.monotonic() - pressed < 1.0     # was up to 60 s
    finally:
        blocker.rollback()
        blocker.close()
        t.join(70)
    result = done["r"]
    assert result.cancelled and not result.failed and not result.deferred
    assert store.is_empty()                                  # read again by the next scan
    store.close()


def test_main_window_says_which_files_were_left_for_the_next_scan(qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QMessageBox
    from moum_deck.library.scanner import ScanResult
    from moum_deck.ui.main_window import MainWindow

    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    w = MainWindow()
    qtbot.addWidget(w)
    try:
        w._startup_done = True
        w._job_kind = "scan"
        w._on_job_finished("scan", ScanResult(added_or_updated=[tmp_path / "a.wav"],
                                              deferred=[tmp_path / "b.wav", tmp_path / "c.wav"]))
        assert any("2 file(s) were left for the next scan" in t for t in warned)
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()
