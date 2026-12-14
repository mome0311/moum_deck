"""S1 (moum player interop): the local library in WAL mode (D2) and picking up commits made
by another process through PRAGMA data_version (D1). Every database here lives in tmp_path."""
import multiprocessing
import os
import sqlite3
import stat
import time
from pathlib import Path

import pytest

from moum_deck.library import paths
from moum_deck.library.db import LibraryStore, is_network_path, open_store
from moum_deck.library.manager import LibraryManager
from moum_deck.library.models import Track


def _journal_mode(path) -> str:
    c = sqlite3.connect(path)
    try:
        return c.execute("PRAGMA journal_mode").fetchone()[0].lower()
    finally:
        c.close()


def _insert_external(path, rel_path, title="ext", playlist=None):
    """What another process (moum player) would do: its own connection, a short transaction."""
    c = sqlite3.connect(path, timeout=5.0)
    try:
        c.execute("INSERT INTO tracks (rel_path, title, added_at) VALUES (?, ?, '2026-01-01T00:00:00+00:00')",
                  (rel_path, title))
        if playlist:
            c.execute("INSERT INTO playlists (name, created_at) VALUES (?, '2026-01-01')", (playlist,))
        c.commit()
    finally:
        c.close()


# ---- D2: WAL for the local library only ---------------------------------------------------------
def test_local_library_opens_in_wal(tmp_path):
    m = LibraryManager()
    store, _ = m.stores["local"]
    assert store.wal and not store.in_memory
    db = paths.local_library_db_path()
    assert _journal_mode(db) == "wal"
    assert store._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    m.close_all()


def test_usb_store_and_plain_store_stay_in_rollback_journal(tmp_path):
    usb = tmp_path / "usb"
    LibraryStore(paths.usb_store_db_path(usb)).close()
    m = LibraryManager()
    m.add_usb_store(str(usb))
    usb_store, _ = m.stores[str(usb)]
    assert not usb_store.wal
    assert _journal_mode(paths.usb_store_db_path(usb)) == "delete"
    plain = LibraryStore(tmp_path / "plain.db")             # default: no WAL
    assert not plain.wal and _journal_mode(tmp_path / "plain.db") == "delete"
    plain.close()
    m.close_all()


def test_close_leaves_no_wal_content(tmp_path):
    db = tmp_path / "lib.db"
    s = LibraryStore(db, wal=True)
    for i in range(200):
        s.upsert_track(Track(id=None, rel_path=f"/m/{i}.wav", title=f"t{i}"))
    wal = Path(str(db) + "-wal")
    assert wal.exists() and wal.stat().st_size > 0          # the changes really went to the WAL
    s.close()
    assert not wal.exists() or wal.stat().st_size == 0
    # the main file alone now holds everything (what a backup of the file would see)
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    assert c.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 200
    c.close()


def test_manager_close_all_checkpoints_the_local_library(tmp_path):
    m = LibraryManager()
    store, _ = m.stores["local"]
    for i in range(50):
        store.upsert_track(Track(id=None, rel_path=f"/m/{i}.wav", title=f"t{i}"))
    m.close_all()
    wal = Path(str(paths.local_library_db_path()) + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0


def test_read_only_file_keeps_its_journal_mode(tmp_path):
    db = tmp_path / "ro.db"
    s = LibraryStore(db)
    s.upsert_track(Track(id=None, rel_path="a.wav", title="a"))
    s.close()
    os.chmod(db, stat.S_IREAD)
    try:
        s2, problem = open_store(db, wal=True)
        assert problem == "" and not s2.in_memory
        assert not s2.wal and s2.track_count() == 1
        s2.close()
    finally:
        os.chmod(db, stat.S_IWRITE | stat.S_IREAD)
    assert _journal_mode(db) == "delete"


def test_network_paths_are_not_switched_to_wal(tmp_path, monkeypatch):
    assert is_network_path(r"\\server\share\moum_deck\local_library.db")
    assert is_network_path("//server/share/local_library.db")
    assert not is_network_path(tmp_path / "local_library.db")
    from moum_deck.library import db as dbmod
    monkeypatch.setattr(dbmod, "is_network_path", lambda p: True)
    s = LibraryStore(tmp_path / "net.db", wal=True)
    assert not s.wal and _journal_mode(tmp_path / "net.db") == "delete"
    s.close()


def test_damaged_wal_library_is_replaced(tmp_path):
    db = paths.local_library_db_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    db.write_bytes(b"not a database" * 200)
    Path(str(db) + "-wal").write_bytes(b"x" * 100)       # (SQLite itself drops junk side files on open)
    Path(str(db) + "-shm").write_bytes(b"y" * 100)
    m = LibraryManager()
    store, _ = m.stores["local"]
    assert not store.in_memory and store.wal and store.track_count() == 0
    assert list(db.parent.glob("local_library.db.corrupt-*"))
    m.close_all()


def test_quarantine_moves_wal_side_files_too(tmp_path):
    from moum_deck.library.db import quarantine_db_files

    db = tmp_path / "local_library.db"
    for name, data in (("", b"main"), ("-wal", b"wal"), ("-shm", b"shm")):
        Path(str(db) + name).write_bytes(data)
    target = quarantine_db_files(db)
    assert not db.exists() and not Path(str(db) + "-wal").exists() and not Path(str(db) + "-shm").exists()
    assert Path(str(target) + "-wal").read_bytes() == b"wal"
    assert Path(str(target) + "-shm").read_bytes() == b"shm"


# ---- D1: commits by another connection ----------------------------------------------------------
def test_external_commit_is_detected_and_own_writes_are_not(tmp_path):
    db = tmp_path / "lib.db"
    s = LibraryStore(db, wal=True)
    s.upsert_track(Track(id=None, rel_path="/m/own.wav", title="own"))
    assert len(s.all_tracks()) == 1
    assert not s.poll_external_change()                     # our own write
    _insert_external(db, "/m/player.wav", "from player")
    assert s.poll_external_change()
    assert not s.poll_external_change()                     # reported once
    s.invalidate_track_cache()
    assert {t.title for t in s.all_tracks()} == {"own", "from player"}
    s.close()


def test_poll_never_waits_for_a_busy_connection(tmp_path):
    db = tmp_path / "lib.db"
    s = LibraryStore(db, wal=True)
    _insert_external(db, "/m/x.wav")
    with s._lock:                                           # a background thread of ours is in a query
        t0 = time.perf_counter()
        assert s.poll_external_change() is False
        assert time.perf_counter() - t0 < 0.2
    assert s.poll_external_change()                         # seen on the next tick instead
    s.close()


def test_poll_on_rollback_journal_store_too(tmp_path):
    db = tmp_path / "lib.db"
    s = LibraryStore(db)                                    # not WAL (e.g. WAL could not be enabled)
    _insert_external(db, "/m/x.wav")
    assert s.poll_external_change()
    s.close()


def test_in_memory_store_never_reports_changes():
    s = LibraryStore(":memory:")
    assert s.poll_external_change() is False
    s.close()
    assert s.poll_external_change() is False


def test_manager_sees_the_new_track_after_reload(tmp_path):
    m = LibraryManager()
    store, _ = m.stores["local"]
    store.upsert_track(Track(id=None, rel_path=str(tmp_path / "a.wav"), title="a"))
    assert len(m.browse().rows) == 1
    _insert_external(paths.local_library_db_path(), str(tmp_path / "b.wav"), "b", playlist="from player")
    assert len(m.browse().rows) == 1                        # cached until reloaded
    assert m.poll_local_external_change()
    m.reload_local_after_external_change()
    assert {r.track.title for r in m.browse().rows} == {"a", "b"}
    assert [p.name for p in store.list_playlists()] == ["from player"]
    m.close_all()


def test_usb_store_changes_are_not_polled(tmp_path):
    usb = tmp_path / "usb"
    LibraryStore(paths.usb_store_db_path(usb)).close()
    m = LibraryManager()
    m.add_usb_store(str(usb))
    _insert_external(paths.usb_store_db_path(usb), "x.wav")
    assert m.poll_local_external_change() is False
    m.close_all()


# ---- D1: the UI side ---------------------------------------------------------------------------------
def test_watcher_waits_for_idle_before_reloading(qtbot):
    from moum_deck.ui.library_watch import ExternalChangeWatcher

    changes = [True]
    idle = [False]
    applied = []
    w = ExternalChangeWatcher(lambda: changes.pop() if changes else False, lambda: idle[0],
                              lambda: applied.append(1))
    w.tick()
    assert w.pending and applied == []                      # busy: remembered, not applied
    w.tick()
    assert w.pending and applied == []
    idle[0] = True
    w.tick()
    assert applied == [1] and not w.pending
    w.tick()
    assert applied == [1]                                   # nothing new


def test_watcher_survives_a_failing_poll(qtbot):
    from moum_deck.ui.library_watch import ExternalChangeWatcher

    def boom():
        raise sqlite3.OperationalError("disk I/O error")
    w = ExternalChangeWatcher(boom, lambda: True, lambda: None)
    w.tick()                                                # logged, not raised


def test_drag_context_marks_the_window_busy():
    from moum_deck.ui.library_watch import drag_in_progress, is_dragging

    assert not is_dragging()
    with drag_in_progress():
        assert is_dragging()
    assert not is_dragging()


def _release_leaked_mouse_button(w):
    """An earlier test's QTest.mousePress without a matching release leaves Qt's global
    QApplication.mouseButtons() at LeftButton - which the idle check (correctly) reads as
    'the user is pressing'. Release it, as a real mouse would."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    for button in (Qt.LeftButton, Qt.RightButton, Qt.MiddleButton):
        if QApplication.mouseButtons() & button:
            QTest.mouseRelease(w, button)
    assert QApplication.mouseButtons() == Qt.NoButton


def _close_window(w):
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def test_main_window_shows_a_track_added_by_another_process(qtbot, tmp_path):
    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    qtbot.addWidget(w)
    _release_leaked_mouse_button(w)
    try:
        assert w._external_watch.timer.isActive()
        store, _ = w.library.stores["local"]
        assert store.wal
        assert w.library_widget.model.rowCount() == 0
        _insert_external(paths.local_library_db_path(), str(tmp_path / "new.wav"), "player import",
                         playlist="player list")
        w._job_kind = "scan"                                 # busy: detected but not applied yet
        w._external_watch.tick()
        assert w._external_watch.pending and w.library_widget.model.rowCount() == 0
        w._job_kind = None
        w._external_watch.tick()
        assert not w._external_watch.pending
        assert [t.title for t in w.library_widget.model.tracks] == ["player import"]
        assert "player list" in [p.name for p in w.library_widget._playlists]
    finally:
        _close_window(w)


def test_main_window_drops_a_playlist_deleted_elsewhere(qtbot, tmp_path):
    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    qtbot.addWidget(w)
    _release_leaked_mouse_button(w)
    try:
        store, _ = w.library.stores["local"]
        pid = store.create_playlist("gone soon")
        w._refresh_library_view()
        w._selected_playlist_id = pid
        c = sqlite3.connect(paths.local_library_db_path())
        c.execute("DELETE FROM playlists WHERE id = ?", (pid,))
        c.commit()
        c.close()
        w._external_watch.tick()
        assert w._selected_playlist_id is None
        assert w.library_widget._playlists == []
    finally:
        _close_window(w)


# ---- concurrency: two processes on one database ------------------------------------------------------
STRESS_ROUNDS = 300


def _stress_worker(db_path: str, tag: str, appdata: str, rounds: int, queue, ready, go):
    """One 'application' (deck-like store in WAL mode) reading and writing in a loop."""
    os.environ["MOUM_DECK_APP_DATA_DIR"] = appdata           # never the real app data, whatever happens
    errors: list[str] = []
    in_memory = False
    seen = 0
    try:
        ready.release()
        go.wait(60)                                          # both open the database at the same moment
        store, problem = open_store(Path(db_path), wal=True)
        in_memory = store.in_memory
        if problem:
            errors.append(f"open problem: {problem}")
        pid = store.create_playlist(f"list {tag}")
        ids = []
        for i in range(rounds):
            try:
                tid = store.upsert_track(Track(id=None, rel_path=f"/{tag}/{i}.wav", title=f"{tag}{i}"))
                ids.append(tid)
                store.update_track_fields(tid, rating=i % 6, genre=tag)
                if i % 10 == 0:
                    store.set_playlist_tracks(pid, ids[-20:])
                    store.record_play(tid)
                store.search(query=tag[:1])
                store.list_playlists()
                if store.poll_external_change():
                    seen += 1
                    store.invalidate_track_cache()
                store.all_tracks()
            except sqlite3.Error as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
        store.close()
    except Exception as exc:  # noqa: BLE001 - reported to the parent
        errors.append(f"{type(exc).__name__}: {exc}")
    queue.put((tag, in_memory, errors, seen))


@pytest.mark.parametrize("pre_created", [True, False])
def test_two_processes_read_and_write_concurrently(tmp_path, pre_created):
    db = tmp_path / "shared" / "local_library.db"
    if pre_created:
        LibraryStore(db, wal=True).close()
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    ready, go = ctx.Semaphore(0), ctx.Event()
    appdata = str(tmp_path / "appdata_children")
    procs = [ctx.Process(target=_stress_worker, args=(str(db), tag, appdata, STRESS_ROUNDS, queue, ready, go))
             for tag in ("deck", "player")]
    for p in procs:
        p.start()
    for _ in procs:
        assert ready.acquire(timeout=60)
    go.set()
    results = [queue.get(timeout=180) for _ in procs]
    for p in procs:
        p.join(timeout=60)
        assert p.exitcode == 0
    for tag, in_memory, errors, _seen in results:
        assert not in_memory, f"{tag} fell back to an in-memory library"
        assert errors == [], f"{tag}: {errors[:5]}"
    assert any(seen for *_r, seen in results)              # they really ran side by side
    c = sqlite3.connect(db)
    try:
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert c.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert c.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 2 * STRESS_ROUNDS
        assert c.execute("SELECT COUNT(*) FROM playlists").fetchone()[0] == 2
    finally:
        c.close()
    wal = Path(str(db) + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0



# ---- M6: a USB drive without a moum deck library is never written to -------------------------
def test_a_drive_without_a_moum_deck_library_is_left_alone(tmp_path):
    card = tmp_path / "camera_sd"
    (card / "DCIM").mkdir(parents=True)
    m = LibraryManager()
    assert m.add_usb_store(str(card)) is False
    assert str(card) not in m.stores
    assert sorted(p.name for p in card.iterdir()) == ["DCIM"]                 # no .moum_deck folder made
    stick = tmp_path / "dj_stick"
    LibraryStore(paths.usb_store_db_path(stick)).close()                      # a drive moum deck prepared
    assert m.add_usb_store(str(stick)) is True and str(stick) in m.stores
    assert m.add_usb_store(str(card), create=True) is True                    # only when asked to
    assert paths.usb_store_db_path(card).is_file()
    m.close_all()


def test_main_window_ignores_a_plugged_drive_without_a_library(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from moum_deck.library.usb import RemovableVolume
    from moum_deck.ui.main_window import MainWindow

    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a))
    w = MainWindow()
    qtbot.addWidget(w)
    try:
        card = tmp_path / "camera_sd"
        card.mkdir()
        w._on_usb_change([RemovableVolume(str(card), "sdb1", "vfat")], [])
        assert str(card) not in w.library.stores and list(card.iterdir()) == [] and warned == []
        w._on_usb_change([], [RemovableVolume(str(card), "sdb1", "vfat")])   # pulled again: no error
    finally:
        _close_window(w)


# ---- M7: a library file locked at start-up is taken as soon as it is free --------------------
@pytest.fixture
def short_busy_timeout(monkeypatch):
    from moum_deck.library import db as dbmod
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_MS", 200)


def _lock(path):
    blocker = sqlite3.connect(path)
    blocker.execute("BEGIN EXCLUSIVE")
    return blocker


def test_a_library_locked_at_start_up_is_opened_once_free(tmp_path, short_busy_timeout):
    db = paths.local_library_db_path()
    s = LibraryStore(db)                                  # rollback journal: a writer locks readers out
    s.upsert_track(Track(id=None, rel_path=str(tmp_path / "a.wav"), title="kept"))
    s.close()
    blocker = _lock(db)
    try:
        m = LibraryManager()
        assert m.stores["local"][0].in_memory
        assert [k for k, _m, _d in m.take_problems()] == ["local_locked"]
        assert m.waiting_for_local()
        assert m.reopen_local_if_free() is False                            # still locked: keep waiting
        assert m.waiting_for_local()
    finally:
        blocker.rollback()
        blocker.close()
    assert m.reopen_local_if_free() is True
    store = m.stores["local"][0]
    assert not store.in_memory and [t.title for t in store.all_tracks()] == ["kept"]
    assert [r.track.title for r in m.browse(playable_only=False).rows] == ["kept"]
    assert not m.waiting_for_local() and m.reopen_local_if_free() is False
    m.close_all()


def test_a_stand_in_with_changes_is_kept(tmp_path, short_busy_timeout):
    db = paths.local_library_db_path()
    LibraryStore(db).close()
    blocker = _lock(db)
    try:
        m = LibraryManager()
        m.stores["local"][0].create_playlist("made while locked")
    finally:
        blocker.rollback()
        blocker.close()
    assert not m.waiting_for_local()
    assert m.reopen_local_if_free() is False                                # switching would lose it
    assert m.stores["local"][0].in_memory
    m.close_all()


def test_main_window_switches_to_the_library_once_it_is_free(qtbot, tmp_path, monkeypatch, short_busy_timeout):
    from PySide6.QtWidgets import QMessageBox
    from moum_deck.ui.main_window import MainWindow

    db = paths.local_library_db_path()
    s = LibraryStore(db)                                  # rollback journal: a writer locks readers out
    s.upsert_track(Track(id=None, rel_path=str(tmp_path / "a.wav"), title="kept"))
    s.close()
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    blocker = _lock(db)
    try:
        w = MainWindow()
        qtbot.addWidget(w)
    finally:
        blocker.rollback()
        blocker.close()
    try:
        assert w.library.stores["local"][0].in_memory and w._local_reopen_timer.isActive()
        assert any("temporary library is used for now" in t for t in warned)
        w._try_reopen_local_library()
        assert not w.library.stores["local"][0].in_memory and not w._local_reopen_timer.isActive()
        assert [t.title for t in w.library_widget.model.tracks] == ["kept"]
        assert "changes are saved again" in w.statusBar().currentMessage()
    finally:
        _close_window(w)


def test_the_retry_gives_up_at_once_while_the_library_is_locked(tmp_path, monkeypatch):
    """The retry runs on the GUI thread every 10 s: a still-locked file must not hold the window
    for the usual busy wait (5 s), and the library opened by the retry waits as usual again."""
    import time
    from moum_deck.library import db as dbmod
    db = paths.local_library_db_path()
    LibraryStore(db).close()                              # rollback journal: a writer locks readers out
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_MS", 200)    # a quick start-up for the test
    blocker = _lock(db)
    try:
        m = LibraryManager()
        assert m.waiting_for_local()
        monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_MS", 5000)   # the real busy wait from here on
        started = time.monotonic()
        assert m.reopen_local_if_free() is False
        assert time.monotonic() - started < 1.0
        assert m.waiting_for_local()
    finally:
        blocker.rollback()
        blocker.close()
    assert m.reopen_local_if_free() is True
    real = m.stores["local"][0]
    assert real._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    m.close_all()
