"""R2 (moum player interop): moum player rewrites a file's tags, then INSERT OR REPLACEs a row in
rescan_requests; moum deck re-reads the tag columns of exactly those files (never BPM, key,
rating, cues, loops, grid) and deletes the rows. Every database lives in tmp_path."""
import os
import sqlite3
import stat
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from moum_deck.library import paths
from moum_deck.library.db import LibraryStore, open_store
from moum_deck.library.models import BeatGridRecord, CuePointRecord, LoopRecord
from moum_deck.library.scanner import apply_rescan_requests, scan_folder


def _flac(path: Path, title: str, artist: str = "Artist", genre: str = "House") -> Path:
    from mutagen.flac import FLAC
    path.parent.mkdir(parents=True, exist_ok=True)
    sr = 8000
    t = np.arange(sr // 2) / sr
    sf.write(str(path), (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), sr, format="FLAC")
    f = FLAC(str(path))
    f["title"], f["artist"], f["genre"] = title, artist, genre
    f.save()
    return path


def _retag_file(path: Path, **tags):
    """What moum player does to the file (then the mtime moves on)."""
    from mutagen.flac import FLAC
    f = FLAC(str(path))
    for k, v in tags.items():
        f[k] = v
    f.save()
    st = path.stat()
    os.utime(path, (st.st_atime, st.st_mtime + 2))


def _request(db: Path, rel_path: str, stamp: str = "2026-11-14T00:00:00+00:00"):
    """moum player's agreed SQL: one short transaction on its own connection."""
    c = sqlite3.connect(db, timeout=5.0)
    try:
        c.execute("INSERT OR REPLACE INTO rescan_requests (rel_path, requested_at, source) VALUES (?, ?, 'player')",
                  (rel_path, stamp))
        c.commit()
    finally:
        c.close()


def _rows(db: Path) -> list[tuple]:
    c = sqlite3.connect(db)
    try:
        return c.execute("SELECT rel_path, requested_at FROM rescan_requests ORDER BY rel_path").fetchall()
    finally:
        c.close()


@pytest.fixture
def lib(tmp_path):
    music = tmp_path / "Music"
    a = _flac(music / "a.flac", "Old A")
    b = _flac(music / "b.flac", "Old B")
    db = tmp_path / "lib.db"
    store = LibraryStore(db, wal=True)
    scan_folder(store, music, None)
    yield store, db, a, b
    store.close()


def test_table_is_created_and_matches_the_agreed_shape(tmp_path):
    db = tmp_path / "lib.db"
    LibraryStore(db).close()
    c = sqlite3.connect(db)
    cols = [(r[1], r[2].upper(), r[5]) for r in c.execute("PRAGMA table_info(rescan_requests)")]
    c.close()
    assert cols == [("rel_path", "TEXT", 1), ("requested_at", "TEXT", 0), ("source", "TEXT", 0)]


def test_only_the_requested_file_is_reread(lib):
    store, db, a, b = lib
    ta = store.get_track_by_path(str(a))
    store.update_track_fields(ta.id, bpm=128.0, musical_key="8A", rating=4, comment="mine")
    store.set_cue_points(ta.id, [CuePointRecord(index=1, position_sec=1.5, color="#ff0000", name="drop")])
    store.set_loops(ta.id, [LoopRecord(start_sec=1.0, end_sec=2.0)])
    store.set_beatgrid(ta.id, BeatGridRecord(bpm=128.0, first_beat_sec=0.1))
    _retag_file(a, title="New A", artist="New Artist", genre="Techno")
    _retag_file(b, title="New B")                       # changed, but nobody asked: left alone
    _request(db, str(a))

    result = apply_rescan_requests(store)
    assert (result.updated, result.failed, result.missing) == (1, 0, 0)

    ta2 = store.get_track_by_path(str(a))
    assert (ta2.title, ta2.artist, ta2.genre) == ("New A", "New Artist", "Techno")
    assert (ta2.id, ta2.bpm, ta2.musical_key, ta2.rating, ta2.comment) == (ta.id, 128.0, "8A", 4, "mine")
    assert [(c.index, c.position_sec, c.name) for c in store.get_cue_points(ta.id)] == [(1, 1.5, "drop")]
    assert [(l.start_sec, l.end_sec) for l in store.get_loops(ta.id)] == [(1.0, 2.0)]
    assert store.get_beatgrid(ta.id).bpm == 128.0
    assert store.get_track_by_path(str(b)).title == "Old B"
    assert _rows(db) == []                               # handled -> deleted
    assert store.get_scan_mtimes()[str(a)] == a.stat().st_mtime   # a manual Rescan skips it now


def test_the_shared_track_objects_follow(lib):
    store, db, a, _b = lib
    shown = next(t for t in store.all_tracks() if t.rel_path == str(a))
    _retag_file(a, title="Shown")
    _request(db, str(a))
    apply_rescan_requests(store)
    assert shown.title == "Shown"                        # the list's Track object was patched


def test_genre_edited_in_moum_deck_gives_way_to_the_file(lib):
    """Agreed: the file wins (same as a Rescan of a changed file)."""
    store, db, a, _b = lib
    ta = store.get_track_by_path(str(a))
    store.update_track_fields(ta.id, genre="Edited in deck")
    _retag_file(a, genre="From player")
    _request(db, str(a))
    apply_rescan_requests(store)
    assert store.get_track_by_path(str(a)).genre == "From player"


def test_a_newer_request_for_the_same_file_survives(lib):
    store, db, a, _b = lib
    _request(db, str(a), "2026-11-14T00:00:00+00:00")
    pending = store.pending_rescan_requests()
    _request(db, str(a), "2026-11-14T00:00:05+00:00")   # player wrote again during our re-read
    store.clear_rescan_requests(pending)
    assert _rows(db) == [(str(a), "2026-11-14T00:00:05+00:00")]


def test_unknown_and_missing_paths_are_dropped(lib, tmp_path):
    store, db, a, _b = lib
    _request(db, str(tmp_path / "not in library.flac"))
    a.unlink()
    _request(db, str(a))
    result = apply_rescan_requests(store)
    assert result.updated == 0 and result.missing == 1
    assert _rows(db) == []
    assert store.get_track_by_path(str(a)) is not None  # the row stays (removal is the user's call)


def test_a_file_that_cannot_be_opened_keeps_its_request(lib, monkeypatch):
    store, db, a, _b = lib
    from moum_deck.library import scanner

    def locked(path, **_kw):
        raise PermissionError(13, "in use")
    monkeypatch.setattr(scanner, "_read_tags", locked)
    _request(db, str(a))
    result = apply_rescan_requests(store)
    assert result.failed == 1
    assert _rows(db) == [(str(a), "2026-11-14T00:00:00+00:00")]


def test_mutagen_error_keeps_the_stored_tags_and_the_request(lib, monkeypatch):
    store, db, a, _b = lib
    from moum_deck.library import tags

    def broken(path, *args, **kwargs):
        raise ValueError("garbled tag block")
    monkeypatch.setattr(tags.mutagen, "File", broken)
    _request(db, str(a))
    result = apply_rescan_requests(store)
    assert (result.updated, result.failed) == (0, 1)
    assert store.get_track_by_path(str(a)).title == "Old A"      # not overwritten with the file name
    assert _rows(db) == [(str(a), "2026-11-14T00:00:00+00:00")]


def test_nothing_requested_writes_nothing(lib, monkeypatch):
    store, _db, _a, _b = lib
    monkeypatch.setattr(store, "clear_rescan_requests", lambda *_: pytest.fail("no write expected"))
    assert apply_rescan_requests(store).updated == 0


def test_old_database_without_the_table_gets_it(tmp_path):
    db = tmp_path / "old.db"
    LibraryStore(db).close()
    c = sqlite3.connect(db)
    c.execute("DROP TABLE rescan_requests")             # as every deck before R2 left it
    c.commit()
    c.close()
    s = LibraryStore(db)
    assert s.has_rescan_requests and s.pending_rescan_requests() == []
    s.close()


def test_read_only_file_without_the_table_still_opens(tmp_path):
    db = tmp_path / "ro.db"
    LibraryStore(db).close()
    c = sqlite3.connect(db)
    c.execute("DROP TABLE rescan_requests")
    c.commit()
    c.close()
    os.chmod(db, stat.S_IREAD)
    try:
        s, _ = open_store(db, allow_recreate=False)
        assert not s.has_rescan_requests
        assert s.pending_rescan_requests() == [] and apply_rescan_requests(s).updated == 0
        s.close()
    finally:
        os.chmod(db, stat.S_IWRITE | stat.S_IREAD)


# ---- the main window ----------------------------------------------------------------------------
def _wait(qapp, cond, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def _close(w):
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def _release_mouse(w):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    for button in (Qt.LeftButton, Qt.RightButton, Qt.MiddleButton):
        if QApplication.mouseButtons() & button:
            QTest.mouseRelease(w, button)


def test_main_window_rereads_a_requested_file(qapp, tmp_path):
    from moum_deck.ui.main_window import MainWindow

    music = tmp_path / "Music"
    a = _flac(music / "a.flac", "Old A")
    w = MainWindow()
    try:
        _release_mouse(w)
        assert w._on_scan_folder(str(music))
        assert _wait(qapp, lambda: w._job_kind is None)
        w._external_watch.tick()                         # start-up check: nothing waiting
        assert _wait(qapp, lambda: w._job_kind is None)
        assert {t.title for t in w.library_widget.model.tracks} == {"Old A"}

        _retag_file(a, title="New A")
        _request(paths.local_library_db_path(), str(a))
        w._external_watch.tick()                         # change seen -> reload -> re-read job
        assert w._job_kind == "rescan"
        assert _wait(qapp, lambda: w._job_kind is None)
        assert {t.title for t in w.library_widget.model.tracks} == {"New A"}
        assert _rows(paths.local_library_db_path()) == []
    finally:
        _close(w)


def test_mutagen_none_or_parse_error_keeps_the_stored_tags(lib, monkeypatch):
    store, db, a, _b = lib
    from moum_deck.library import tags
    _request(db, str(a))

    monkeypatch.setattr(tags.mutagen, "File", lambda *args, **kwargs: None)
    result = apply_rescan_requests(store)
    assert (result.updated, result.failed) == (0, 1)
    assert store.get_track_by_path(str(a)).title == "Old A"
    assert len(_rows(db)) == 1
    monkeypatch.undo()

    def boom(tags_obj):
        raise KeyError("malformed frame")
    monkeypatch.setattr(tags, "_from_vorbis", boom)
    result = apply_rescan_requests(store)
    assert (result.updated, result.failed) == (0, 1)
    assert store.get_track_by_path(str(a)).title == "Old A"
    assert len(_rows(db)) == 1
    # the lenient reader (scan / retag) still falls back to empty tags
    assert tags.read_tags(a).title == "a"


def test_a_request_that_always_fails_is_dropped_after_the_limit(lib, monkeypatch):
    store, db, a, _b = lib
    from moum_deck.library import scanner
    monkeypatch.setattr(scanner, "MAX_RESCAN_ATTEMPTS", 3)

    def broken(path, **_kw):
        raise ValueError("garbled")
    monkeypatch.setattr(scanner, "_read_tags", broken)
    _request(db, str(a))
    for _ in range(2):
        assert apply_rescan_requests(store).failed == 1
        assert len(_rows(db)) == 1
    assert apply_rescan_requests(store).failed == 1         # third failure: given up
    assert _rows(db) == []
    assert apply_rescan_requests(store).failed == 0         # nothing left to do


def test_failure_count_of_a_replaced_request_is_forgotten(lib, monkeypatch):
    store, db, a, _b = lib
    from moum_deck.library import scanner
    monkeypatch.setattr(scanner, "MAX_RESCAN_ATTEMPTS", 5)

    def broken(path, **_kw):
        raise ValueError("garbled")
    monkeypatch.setattr(scanner, "_read_tags", broken)
    _request(db, str(a), "2026-11-14T00:00:00+00:00")
    apply_rescan_requests(store)
    assert (str(a), "2026-11-14T00:00:00+00:00") in scanner._rescan_failures
    _request(db, str(a), "2026-11-14T00:00:09+00:00")     # the player asks again
    apply_rescan_requests(store)
    assert (str(a), "2026-11-14T00:00:00+00:00") not in scanner._rescan_failures
    assert scanner._rescan_failures[(str(a), "2026-11-14T00:00:09+00:00")] == 1


def test_a_file_that_never_reads_stops_the_retry_loop(qapp, tmp_path, monkeypatch):
    from moum_deck.library import scanner
    from moum_deck.ui import main_window
    from moum_deck.ui.main_window import MainWindow

    monkeypatch.setattr(main_window, "RESCAN_RETRY_DELAY_MS", 50)
    monkeypatch.setattr(scanner, "MAX_RESCAN_ATTEMPTS", 2)
    music = tmp_path / "Music"
    a = _flac(music / "a.flac", "Old A")
    w = MainWindow()
    try:
        _release_mouse(w)
        assert w._on_scan_folder(str(music))
        assert _wait(qapp, lambda: w._job_kind is None)
        w._external_watch.tick()
        assert _wait(qapp, lambda: w._job_kind is None)

        jobs = []
        real_begin = w._begin_job

        def counting(kind, *args, **kw):
            ok = real_begin(kind, *args, **kw)
            if ok and kind == "rescan":
                jobs.append(kind)
            return ok
        monkeypatch.setattr(w, "_begin_job", counting)
        monkeypatch.setattr(scanner, "_read_tags",
                            lambda path, **kw: (_ for _ in ()).throw(ValueError("garbled")))
        _request(paths.local_library_db_path(), str(a))
        w._external_watch.tick()
        assert _wait(qapp, lambda: _rows(paths.local_library_db_path()) == [] and w._job_kind is None)
        _wait(qapp, lambda: False, timeout=0.5)              # time for any stray retry
        assert len(jobs) == 2 and w._job_kind is None
    finally:
        _close(w)


def test_unreadable_request_is_tried_again_after_the_delay(qapp, tmp_path, monkeypatch):
    from moum_deck.library import scanner
    from moum_deck.ui import main_window
    from moum_deck.ui.main_window import MainWindow

    monkeypatch.setattr(main_window, "RESCAN_RETRY_DELAY_MS", 200)
    music = tmp_path / "Music"
    a = _flac(music / "a.flac", "Old A")
    w = MainWindow()
    try:
        _release_mouse(w)
        assert w._on_scan_folder(str(music))
        assert _wait(qapp, lambda: w._job_kind is None)
        w._external_watch.tick()
        assert _wait(qapp, lambda: w._job_kind is None)

        real = scanner._read_tags
        monkeypatch.setattr(scanner, "_read_tags",
                            lambda path, **kw: (_ for _ in ()).throw(PermissionError(13, "in use")))
        _retag_file(a, title="New A")
        _request(paths.local_library_db_path(), str(a))
        w._external_watch.tick()
        assert w._job_kind == "rescan"
        assert _wait(qapp, lambda: w._job_kind is None)
        assert len(_rows(paths.local_library_db_path())) == 1      # left for later, no instant retry
        assert w._rescan_check_due is False

        monkeypatch.setattr(scanner, "_read_tags", real)           # the file is free now
        assert _wait(qapp, lambda: _rows(paths.local_library_db_path()) == [] and w._job_kind is None)
        assert {t.title for t in w.library_widget.model.tracks} == {"New A"}
    finally:
        _close(w)


def test_requests_left_while_moum_deck_was_closed_are_read_at_start(qapp, tmp_path):
    from moum_deck.ui.main_window import MainWindow

    music = tmp_path / "Music"
    a = _flac(music / "a.flac", "Old A")
    first = MainWindow()
    _release_mouse(first)
    assert first._on_scan_folder(str(music))
    assert _wait(qapp, lambda: first._job_kind is None)
    _close(first)

    _retag_file(a, title="While closed")
    _request(paths.local_library_db_path(), str(a))
    w = MainWindow()
    try:
        _release_mouse(w)
        w._external_watch.tick()                         # first idle tick after start-up
        assert _wait(qapp, lambda: w._job_kind is None)
        assert {t.title for t in w.library_widget.model.tracks} == {"While closed"}
    finally:
        _close(w)
