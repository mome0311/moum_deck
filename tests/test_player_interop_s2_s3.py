"""S2 / S3 (moum player interop): the additive columns play_history.source and
playlists.updated_at (D4), the deck-only history (D5), folders another process registers in
library_sources being scanned automatically (D6), and moving a damaged database aside while
another process still has it open. Every database here lives in tmp_path."""
import os
import sqlite3
import stat
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from moum_deck.library import db as dbmod
from moum_deck.library import paths
from moum_deck.library import sources as src
from moum_deck.library.db import LibraryOpenError, LibraryStore, open_store, quarantine_db_files
from moum_deck.library.manager import LibraryManager
from moum_deck.library.models import Track
from moum_deck.library.scanner import scan_folder

# moum deck's schema before S2 (tracks with every column an older deck had; play_history and
# playlists without the new columns) - what an existing user's local_library.db looks like
OLD_SCHEMA = """
CREATE TABLE tracks (id INTEGER PRIMARY KEY AUTOINCREMENT, rel_path TEXT UNIQUE NOT NULL,
  title TEXT DEFAULT '', artist TEXT DEFAULT '', album TEXT DEFAULT '', genre TEXT DEFAULT '',
  year INTEGER, duration_sec REAL DEFAULT 0, bpm REAL, musical_key TEXT DEFAULT '',
  rating INTEGER DEFAULT 0, comment TEXT DEFAULT '', added_at TEXT NOT NULL,
  file_format TEXT DEFAULT '', bitrate INTEGER, has_artwork INTEGER DEFAULT 0,
  track_number INTEGER, disc_number INTEGER, file_added_at TEXT);
CREATE TABLE beatgrid (track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
  bpm REAL NOT NULL, first_beat_sec REAL NOT NULL, analysis_version INTEGER DEFAULT 1,
  analysed_bpm REAL, analysed_first_beat_sec REAL);
CREATE TABLE playlists (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE playlist_tracks (playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
  track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE, position INTEGER NOT NULL,
  PRIMARY KEY (playlist_id, track_id));
CREATE TABLE play_history (id INTEGER PRIMARY KEY AUTOINCREMENT,
  track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE, played_at TEXT NOT NULL);
PRAGMA user_version = 1;
"""


def make_old_db(path: Path, n: int = 3):
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.executescript(OLD_SCHEMA)
    for i in range(n):
        c.execute("INSERT INTO tracks (rel_path, title, artist, added_at, bpm, track_number) VALUES (?,?,?,?,?,?)",
                  (f"C:/Music/t{i}.mp3", f"T{i}", "A", "2025-01-01T00:00:00+00:00", 120.0 + i, i + 1))
        c.execute("INSERT INTO play_history (track_id, played_at) VALUES (?, ?)",
                  (i + 1, f"2025-02-0{i + 1}T00:00:00+00:00"))
    c.execute("INSERT INTO playlists (name, created_at) VALUES ('mix', '2025-01-01')")
    c.executemany("INSERT INTO playlist_tracks VALUES (1, ?, ?)", [(1, 0), (2, 1)])
    c.commit()
    c.close()


def _dump(path: Path, table: str) -> list[tuple]:
    c = sqlite3.connect(path)
    try:
        return c.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
    finally:
        c.close()


def _columns(path: Path, table: str) -> list[str]:
    c = sqlite3.connect(path)
    try:
        return [r[1] for r in c.execute(f"PRAGMA table_info({table})")]
    finally:
        c.close()


def _wav(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sr = 8000
    t = np.arange(sr // 2) / sr
    sf.write(str(path), (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), sr)
    return path


# ---- D4: additive columns ------------------------------------------------------------------------
def test_old_schema_gets_the_new_columns_and_keeps_its_data(tmp_path):
    db = tmp_path / "old.db"
    make_old_db(db)
    tracks_before = _dump(db, "tracks")
    track_cols_before = _columns(db, "tracks")
    history_before = _dump(db, "play_history")
    playlists_before = _dump(db, "playlists")

    s = LibraryStore(db)
    assert s.has_history_source and s.has_playlist_updated_at and not s.newer_schema
    s.close()

    assert _columns(db, "play_history")[-1] == "source"          # appended at the end
    # updated_at (D4), then origin / origin_key (D-4 player_changes), appended at the end
    assert _columns(db, "playlists")[-3:] == ["updated_at", "origin", "origin_key"]
    # tracks: only R3's release columns, appended at the end (the positional fast path relies on it)
    assert _columns(db, "tracks") == track_cols_before + list(dbmod.RELEASE_COLUMNS)
    assert [r[:len(track_cols_before)] for r in _dump(db, "tracks")] == tracks_before
    assert {r[len(track_cols_before):] for r in _dump(db, "tracks")} == {("", "", "")}
    assert [r[:3] for r in _dump(db, "play_history")] == history_before
    assert {r[3] for r in _dump(db, "play_history")} == {"deck"}  # old plays were all moum deck's
    assert [r[:3] for r in _dump(db, "playlists")] == playlists_before
    assert [r[3] for r in _dump(db, "playlists")] == [None]       # unknown until it changes
    c = sqlite3.connect(db)
    assert c.execute("PRAGMA user_version").fetchone()[0] == dbmod.SCHEMA_VERSION == 1
    c.close()

    again = LibraryStore(db)                                       # second open: nothing to migrate
    assert [t.title for t in again.all_tracks()] == ["T0", "T1", "T2"]
    assert again.all_tracks()[1].track_number == 2
    assert len(again.get_history()) == 3
    again.close()


def test_new_database_has_the_columns_too(tmp_path):
    db = tmp_path / "new.db"
    LibraryStore(db).close()
    assert "source" in _columns(db, "play_history") and "updated_at" in _columns(db, "playlists")
    assert "source" not in _columns(db, "tracks") and "updated_at" not in _columns(db, "tracks")
    assert _columns(db, "tracks")[-3:] == list(dbmod.RELEASE_COLUMNS)


def test_an_older_deck_inserts_still_work_after_the_migration(tmp_path):
    """An older moum deck (or moum player following its SQL) names only the old columns."""
    db = tmp_path / "old.db"
    make_old_db(db, n=1)
    LibraryStore(db).close()
    c = sqlite3.connect(db)
    c.execute("PRAGMA foreign_keys = ON")
    c.execute("INSERT INTO tracks (rel_path, title, artist, album, genre, year, duration_sec, bpm, musical_key, "
              "rating, comment, added_at, file_format, bitrate, has_artwork, track_number, disc_number, "
              "file_added_at) VALUES ('C:/Music/new.mp3','New','','','',NULL,0,NULL,'',0,'',"
              "'2026-01-01T00:00:00+00:00','',NULL,0,NULL,NULL,NULL)")
    c.execute("INSERT INTO play_history (track_id, played_at) VALUES (2, '2026-03-01T00:00:00+00:00')")
    c.execute("INSERT INTO playlists (name, created_at) VALUES ('old deck list', '2026-03-01')")
    c.execute("INSERT INTO playlist_tracks (playlist_id, track_id, position) VALUES (2, 2, 0)")
    c.commit()
    assert c.execute("SELECT source FROM play_history WHERE track_id = 2").fetchone()[0] == "deck"
    assert c.execute("SELECT updated_at FROM playlists WHERE id = 2").fetchone()[0] is None
    c.close()
    s = LibraryStore(db)
    assert [t.title for t in s.all_tracks()] == ["T0", "New"]
    assert s.get_history()[0] == (2, "2026-03-01T00:00:00+00:00")
    assert [p.name for p in s.list_playlists()] == ["mix", "old deck list"]
    s.close()


def test_a_column_added_by_another_connection_meanwhile_is_not_an_error(tmp_path, monkeypatch):
    """Two moum decks opening one old file at the same moment: both see the column missing,
    one ALTER wins and the other gets "duplicate column name" - that one must carry on (and
    must not drop to an in-memory library)."""
    db = tmp_path / "old.db"
    make_old_db(db)
    LibraryStore(db).close()                      # the "other" deck already added the columns
    real = LibraryStore._has_column
    lied: list[tuple[str, str]] = []

    def stale_view(self, table, column):         # what this deck saw just before the other one's ALTER
        if (table, column) in (("play_history", "source"), ("playlists", "updated_at")) \
                and (table, column) not in lied:
            lied.append((table, column))
            return False
        return real(self, table, column)
    monkeypatch.setattr(LibraryStore, "_has_column", stale_view)
    store, problem = open_store(db, wal=True)
    assert problem == "" and not store.in_memory
    assert store.has_history_source and store.has_playlist_updated_at
    assert len(lied) == 2                         # both ALTERs really ran into the duplicate
    store.record_play(1)
    store.close()


def test_add_column_tolerates_duplicates_but_not_other_errors(tmp_path):
    s = LibraryStore(tmp_path / "lib.db")
    s._add_column("tracks", "file_added_at", "TEXT")          # already there: the race's outcome
    s._add_column("play_history", "source", "TEXT DEFAULT 'deck'")
    with pytest.raises(sqlite3.OperationalError):
        s._add_column("no_such_table", "x", "TEXT")
    s.close()


def test_threads_opening_one_old_file_together_never_fall_back(tmp_path):
    for round_no in range(5):
        db = tmp_path / f"old{round_no}.db"
        make_old_db(db)
        barrier = threading.Barrier(4)
        results = []

        def opener():
            barrier.wait()
            store, problem = open_store(db, wal=True)
            results.append((store.in_memory, problem, store.has_history_source, store.has_playlist_updated_at))
            store.close()
        threads = [threading.Thread(target=opener) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        assert results == [(False, "", True, True)] * 4, results


def test_read_only_file_without_the_new_columns_still_opens(tmp_path):
    db = tmp_path / "ro.db"
    s = LibraryStore(db)
    tid = s.upsert_track(Track(id=None, rel_path="a.wav", title="a"))
    s.record_play(tid)
    s.close()
    c = sqlite3.connect(db)
    c.execute("ALTER TABLE play_history DROP COLUMN source")      # as an older deck left it
    c.execute("ALTER TABLE playlists DROP COLUMN updated_at")
    for col in dbmod.RELEASE_COLUMNS:
        c.execute(f"ALTER TABLE tracks DROP COLUMN {col}")
    c.commit()
    c.close()
    os.chmod(db, stat.S_IREAD)
    try:
        try:
            s2, _ = open_store(db, allow_recreate=False)
        except LibraryOpenError:
            pytest.fail("a write-protected file must stay readable")
        assert not s2.has_history_source and not s2.has_playlist_updated_at
        assert not s2.has_release_columns
        (t,) = s2.all_tracks()                                     # the fast path copes without them
        assert t.title == "a" and (t.album_artist, t.label, t.catalog_no) == ("", "", "")
        assert s2.get_track(tid).album_artist == ""
        assert s2.get_history() == [(tid, s2.get_history()[0][1])]
        assert s2.playlist_updated_at(1) is None
        s2.close()
    finally:
        os.chmod(db, stat.S_IWRITE | stat.S_IREAD)


# ---- D4: playlists.updated_at --------------------------------------------------------------------
def test_playlist_changes_stamp_updated_at(tmp_path, monkeypatch):
    clock = iter(f"2026-05-01T00:00:{i:02d}+00:00" for i in range(60))
    monkeypatch.setattr(dbmod, "_now", lambda: next(clock))
    s = LibraryStore(tmp_path / "lib.db")
    t1 = s.upsert_track(Track(id=None, rel_path="/m/1.wav", title="1"))
    t2 = s.upsert_track(Track(id=None, rel_path="/m/2.wav", title="2"))
    pid = s.create_playlist("list")
    created = s.playlist_updated_at(pid)
    assert created and created == s.get_playlist(pid).created_at
    other = s.create_playlist("other")
    other_stamp = s.playlist_updated_at(other)

    s.set_playlist_tracks(pid, [t1, t2])                           # add
    after_add = s.playlist_updated_at(pid)
    assert after_add > created
    s.set_playlist_tracks(pid, [t2, t1])                           # reorder
    after_reorder = s.playlist_updated_at(pid)
    assert after_reorder > after_add
    s.rename_playlist(pid, "renamed")
    after_rename = s.playlist_updated_at(pid)
    assert after_rename > after_reorder
    s.delete_tracks([t1])                                          # a track leaves the playlist
    after_delete = s.playlist_updated_at(pid)
    assert after_delete > after_rename
    s.delete_track(t2)                                             # the single-track path too
    assert s.playlist_updated_at(pid) > after_delete
    assert s.playlist_updated_at(other) == other_stamp             # untouched list keeps its stamp
    s.close()


def test_updated_at_is_iso_utc(tmp_path):
    from datetime import datetime, timezone

    s = LibraryStore(tmp_path / "lib.db")
    pid = s.create_playlist("x")
    s.rename_playlist(pid, "y")
    stamp = datetime.fromisoformat(s.playlist_updated_at(pid))
    assert stamp.utcoffset() == timezone.utc.utcoffset(None)
    s.close()


# ---- D5: history source ----------------------------------------------------------------------------
def test_history_shows_moum_deck_plays_only(tmp_path):
    db = tmp_path / "lib.db"
    s = LibraryStore(db, wal=True)
    a = s.upsert_track(Track(id=None, rel_path="/m/a.wav", title="a"))
    b = s.upsert_track(Track(id=None, rel_path="/m/b.wav", title="b"))
    s.record_play(a)
    c = sqlite3.connect(db)                                        # moum player's own play record
    c.execute("INSERT INTO play_history (track_id, played_at, source) VALUES (?, ?, 'player')",
              (b, "2999-01-01T00:00:00+00:00"))
    c.execute("INSERT INTO play_history (track_id, played_at, source) VALUES (?, ?, NULL)",
              (a, "2000-01-01T00:00:00+00:00"))
    c.commit()
    assert c.execute("SELECT source FROM play_history WHERE id = 1").fetchone()[0] == "deck"
    c.close()
    assert [tid for tid, _ in s.get_history()] == [a, a]           # deck's own + the NULL one
    assert [tid for tid, _ in s.get_history(sources=None)] == [b, a, a]
    assert [tid for tid, _ in s.get_history(sources=("player",))] == [b]
    assert [tid for tid, _ in s.get_history(limit=1)] == [a]
    s.close()


def test_manager_history_and_recent_view_ignore_player_plays(tmp_path):
    m = LibraryManager()
    store, _ = m.stores["local"]
    a = store.upsert_track(Track(id=None, rel_path=str(tmp_path / "a.wav"), title="a"))
    b = store.upsert_track(Track(id=None, rel_path=str(tmp_path / "b.wav"), title="b"))
    store.record_play(a)
    c = sqlite3.connect(paths.local_library_db_path())
    c.execute("INSERT INTO play_history (track_id, played_at, source) VALUES (?, '2999-01-01', 'player')", (b,))
    c.commit()
    c.close()
    assert [(k, t) for k, t, _ in m.history()] == [("local", a)]
    m.close_all()


# ---- D6: folders registered by another process -------------------------------------------------------
def _register_external(db: Path, path: str, kind: str = "folder"):
    """moum player's agreed SQL."""
    c = sqlite3.connect(db, timeout=5.0)
    try:
        c.execute("INSERT OR IGNORE INTO library_sources (kind, path) VALUES (?, ?)", (kind, path))
        c.commit()
    finally:
        c.close()


@pytest.fixture
def music(tmp_path):
    root = tmp_path / "Music"
    own = root / "Deck Folder"
    player = root / "Player Imports"
    _wav(own / "own1.wav")
    _wav(player / "Album" / "p1.wav")
    _wav(player / "Album" / "p2.wav")
    return own, player


def test_first_run_takes_existing_sources_as_known(tmp_path, music):
    own, player = music
    db = tmp_path / "lib.db"
    s = LibraryStore(db)
    src.record_folder(s, own)
    _register_external(db, str(player))                    # before this feature existed: not auto-scanned
    assert src.init_source_cursor(s) is True
    assert src.init_source_cursor(s) is False
    assert src.next_external_folder(s).scan is None
    s.close()


def test_new_external_folder_is_found_once(tmp_path, music):
    own, player = music
    db = tmp_path / "lib.db"
    s = LibraryStore(db)
    src.record_folder(s, own)
    src.init_source_cursor(s)
    _register_external(db, src._norm(str(player)))         # the agreed spelling: normcase + normpath
    check = src.next_external_folder(s)
    assert check.scan is not None and src._norm(check.scan["path"]) == src._norm(str(player))
    assert src.next_external_folder(s).scan is None         # handled: never offered again
    s.close()
    again = LibraryStore(db)                                # the cursor is kept in the database
    assert src.next_external_folder(again).scan is None
    again.close()


def test_other_spellings_of_a_known_folder_are_not_registered_twice(tmp_path, music):
    own, player = music
    db = tmp_path / "lib.db"
    s = LibraryStore(db)
    own_id = src.record_folder(s, own)
    src.init_source_cursor(s)
    variants = [str(own).replace("\\", "/"), str(own) + os.sep]
    if os.name == "nt":
        variants += [str(own).lower(), str(own).upper()]
    for v in variants:
        _register_external(db, v)
    check = src.next_external_folder(s)
    assert check.scan is None
    assert len(check.duplicates) == len(variants)
    assert [r["id"] for r in s.list_source_rows()] == [own_id]
    # and the other way round: moum deck adding a folder moum player registered first
    _register_external(db, src._norm(str(player)))
    pid = src.next_external_folder(s).scan["id"]
    assert src.record_folder(s, str(player)) == pid
    assert src.record_folder(s, str(player).replace("\\", "/") + "/") == pid
    assert len(s.list_source_rows()) == 2
    s.close()


def test_two_spellings_registered_together_scan_once(tmp_path, music):
    _own, player = music
    db = tmp_path / "lib.db"
    s = LibraryStore(db)
    src.init_source_cursor(s)
    _register_external(db, src._norm(str(player)))
    _register_external(db, str(player).replace("\\", "/"))
    first = src.next_external_folder(s)
    assert first.scan is not None
    second = src.next_external_folder(s)
    assert second.scan is None and len(second.duplicates) == 1
    assert len(s.list_source_rows()) == 1
    s.close()


def test_own_imports_missing_and_scanned_folders_are_passed_over(tmp_path, music):
    own, player = music
    db = tmp_path / "lib.db"
    s = LibraryStore(db)
    src.init_source_cursor(s)
    mine = src.record_folder(s, own)                        # moum deck's own (its scan job runs it)
    _register_external(db, str(tmp_path / "unplugged"))     # does not exist
    _register_external(db, str(tmp_path / "lib.xml"), kind="itunes")
    _register_external(db, str(player))
    c = sqlite3.connect(db)
    c.execute("UPDATE library_sources SET last_scanned = '2026-01-01' WHERE path = ?", (str(player),))
    c.commit()
    c.close()
    check = src.next_external_folder(s, own_ids={mine})
    assert check.scan is None and len(check.skipped) == 4
    assert len(s.list_source_rows()) == 4                   # only duplicates are ever removed
    s.close()


@pytest.mark.skipif(os.name != "nt", reason="case-insensitive file names: Windows")
def test_canonical_folder_restores_the_real_case(music):
    _own, player = music
    assert src.canonical_folder(str(player).lower()) == str(player)
    assert src.canonical_folder(str(player).upper().replace("\\", "/") + "/") == str(player)
    missing = str(player).lower() + "\\does not exist"
    assert src.canonical_folder(missing) == str(player) + "\\does not exist"


def test_scan_of_a_lower_cased_registration_adds_no_duplicates(tmp_path, music):
    """A parent folder scanned by moum deck already holds the files; the player registers a
    sub-folder in _norm() spelling - scanning it must update those rows, not add copies."""
    _own, player = music
    s = LibraryStore(tmp_path / "lib.db")
    scan_folder(s, player.parent, None)
    n = s.track_count()
    scan_folder(s, Path(src.canonical_folder(src._norm(str(player)))), None)
    assert s.track_count() == n
    s.close()


# ---- D6: the main window -------------------------------------------------------------------------------
def _release_leaked_mouse_button(w):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    for button in (Qt.LeftButton, Qt.RightButton, Qt.MiddleButton):
        if QApplication.mouseButtons() & button:
            QTest.mouseRelease(w, button)
    assert QApplication.mouseButtons() == Qt.NoButton


def _wait(qapp, cond, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def window(qapp):
    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    _release_leaked_mouse_button(w)
    yield w
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def _titles(w) -> set[str]:
    return {t.title for t in w.library_widget.model.tracks}


def test_main_window_scans_a_folder_moum_player_registered(qapp, window, music):
    own, player = music
    w = window
    w._on_scan_folder(str(own))                              # moum deck's own source
    assert _wait(qapp, lambda: w._job_kind is None)
    _wav(own / "own2.wav")                                   # appears later; nobody rescans `own`
    store = w.library.stores["local"][0]
    assert _titles(w) == {"own1"}

    _register_external(paths.local_library_db_path(), src._norm(str(player)))
    w._external_watch.tick()                                 # detected -> reload -> auto scan
    assert w._job_kind == "scan"
    player_id = max(r["id"] for r in store.list_source_rows())
    assert w._job_source_id == player_id
    assert _wait(qapp, lambda: w._job_kind is None)
    assert _titles(w) == {"own1", "p1", "p2"}                 # only the new source was scanned
    # tracks carry the folder's real spelling (same rows a scan from moum deck would make)
    assert {t.rel_path for t in store.all_tracks() if t.title.startswith("p")} == \
        {str(player / "Album" / "p1.wav"), str(player / "Album" / "p2.wav")}
    sources = src.list_sources(store)
    assert len(sources) == 2
    mine = next(s for s in sources if s.id == player_id)
    assert mine.track_count == 2 and mine.last_scanned        # Settings > Library shows it, scanned
    assert src._norm(str(player)) in [src._norm(f) for f in w.settings.library_folders]

    # the same folder registered again in another spelling: no second source, no second scan
    _register_external(paths.local_library_db_path(), str(player).replace("\\", "/") + "/")
    w._external_watch.tick()
    assert w._job_kind is None
    assert len(store.list_source_rows()) == 2
    w._external_watch.tick()
    assert w._job_kind is None


def test_rescan_of_a_lower_cased_registration_adds_no_duplicates(qapp, window, music):
    """Settings > Library > Rescan on a source moum player registered in _norm() spelling."""
    _own, player = music
    w = window
    _register_external(paths.local_library_db_path(), src._norm(str(player)))
    w._external_watch.tick()
    assert _wait(qapp, lambda: w._job_kind is None)
    store = w.library.stores["local"][0]
    (row,) = store.list_source_rows()
    assert store.track_count() == 2
    _wav(player / "Album" / "p3.wav")
    w._on_source_rescan(row["id"])
    assert w._job_kind == "scan" and w._job_source_id == row["id"]
    assert _wait(qapp, lambda: w._job_kind is None)
    assert {t.rel_path for t in store.all_tracks()} == {str(player / "Album" / f"p{i}.wav") for i in (1, 2, 3)}
    assert len(store.list_source_rows()) == 1


def test_a_check_with_nothing_new_takes_no_write_lock(tmp_path, music, monkeypatch):
    """The check runs after every job and external change: with nothing new it must not write
    (a write would wait for moum player's lock on the GUI thread)."""
    s = LibraryStore(tmp_path / "lib.db", wal=True)
    src.init_source_cursor(s)
    writes = []
    monkeypatch.setattr(s, "set_meta", lambda *a: writes.append(a))
    assert src.next_external_folder(s).scan is None
    assert writes == []
    s.close()


def test_settings_library_section_lists_the_new_source(qapp, window, music):
    _own, player = music
    w = window
    w._open_settings_dialog()
    page = w.settings_page
    _register_external(paths.local_library_db_path(), src._norm(str(player)))
    w._external_watch.tick()
    assert _wait(qapp, lambda: w._job_kind is None)
    store = w.library.stores["local"][0]
    (sid,) = [r["id"] for r in store.list_source_rows()]
    assert sid in page.library_rows and {"rescan", "remove"} <= set(page.library_rows[sid])


def test_registration_during_a_job_is_scanned_after_it(qapp, window, music):
    own, player = music
    w = window
    assert w._on_scan_folder(str(own))
    assert w._job_kind == "scan"
    _register_external(paths.local_library_db_path(), str(player))
    w._external_watch.tick()                                 # busy: change remembered only
    assert w._external_watch.pending
    assert _wait(qapp, lambda: w._job_kind is None)
    w._external_watch.tick()                                 # idle now: reload, then the new folder
    assert w._job_kind == "scan"
    assert _wait(qapp, lambda: w._job_kind is None)
    assert _titles(w) == {"own1", "p1", "p2"}


def test_folder_registered_while_moum_deck_was_closed_is_scanned_at_start(qapp, tmp_path, music):
    from moum_deck.ui.main_window import MainWindow

    _own, player = music
    first = MainWindow()                                     # sets the cursor
    first.close()
    first.controller_manager.stop()
    first.usb_watcher.stop()
    first.audio_engine.close()
    first.library.close_all()
    _register_external(paths.local_library_db_path(), str(player))
    w = MainWindow()
    try:
        _release_leaked_mouse_button(w)
        w._external_watch.tick()                             # first idle tick after start-up
        assert w._job_kind == "scan"
        assert _wait(qapp, lambda: w._job_kind is None)
        assert _titles(w) == {"p1", "p2"}
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()


def test_watcher_after_tick_runs_only_when_nothing_is_pending(qtbot):
    from moum_deck.ui.library_watch import ExternalChangeWatcher

    changes = [True]
    calls = []
    w = ExternalChangeWatcher(lambda: changes.pop() if changes else False, lambda: True,
                              lambda: calls.append("apply"), after_tick=lambda: calls.append("after"))
    w.tick()
    w.tick()
    assert calls == ["apply", "after"]


# ---- moving a damaged database aside while another program has it open --------------------------------
windows_only = pytest.mark.skipif(sys.platform != "win32",
                                  reason="only Windows refuses to rename a file that is open")


def _corrupt(db: Path):
    db.parent.mkdir(parents=True, exist_ok=True)
    db.write_bytes(b"this is not sqlite at all" * 200)


@windows_only
def test_quarantine_waits_for_the_other_program_to_close_the_file(tmp_path):
    db = tmp_path / "local_library.db"
    _corrupt(db)
    holder = sqlite3.connect(db, check_same_thread=False)    # moum player keeping the file open
    threading.Timer(1.0, holder.close).start()
    t0 = time.monotonic()
    store, problem = open_store(db, wal=True)
    assert time.monotonic() - t0 >= 0.8
    assert not store.in_memory and "damaged; kept as" in problem
    assert list(tmp_path.glob("local_library.db.corrupt-*"))
    store.close()


@windows_only
def test_quarantine_gives_up_and_says_why(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "QUARANTINE_RETRY_SEC", 0.6)
    db = tmp_path / "local_library.db"
    _corrupt(db)
    holder = sqlite3.connect(db)
    try:
        with pytest.raises(dbmod.DatabaseInUseError):
            quarantine_db_files(db)
        store, problem = open_store(db, wal=True)
        assert store.in_memory and store.damaged_in_use     # the old behaviour: a temporary library
        assert "moum player" in problem
        store.close()
        assert db.exists() and not list(tmp_path.glob("local_library.db.corrupt-*"))   # left as it was
    finally:
        holder.close()


@windows_only
def test_manager_and_window_warn_about_the_other_app(qapp, monkeypatch):
    from moum_deck.ui.main_window import MainWindow

    monkeypatch.setattr(dbmod, "QUARANTINE_RETRY_SEC", 0.4)
    db = paths.local_library_db_path()
    _corrupt(db)
    holder = sqlite3.connect(db)
    try:
        w = MainWindow(defer_warnings=True)                  # as main.py starts it: warnings queued
        try:
            assert w.library.stores["local"][0].in_memory
            texts = [text for _title, text in w._deferred_warnings]
            assert any("moum player" in t and "could not be set aside" in t for t in texts), texts
        finally:
            w.close()
            w.controller_manager.stop()
            w.usb_watcher.stop()
            w.audio_engine.close()
            w.library.close_all()
    finally:
        holder.close()


def test_quarantine_retries_sharing_violations_only(tmp_path, monkeypatch):
    """Platform-independent: a sharing violation is retried, any other error is not."""
    db = tmp_path / "x.db"
    db.write_bytes(b"x")
    monkeypatch.setattr(dbmod, "QUARANTINE_RETRY_INTERVAL_SEC", 0.01)
    real_replace = Path.replace
    attempts = []

    def flaky(self, target):
        attempts.append(1)
        if len(attempts) < 3:
            exc = PermissionError(13, "in use")
            exc.winerror = 32
            raise exc
        return real_replace(self, target)
    monkeypatch.setattr(Path, "replace", flaky)
    moved = quarantine_db_files(db)
    assert len(attempts) == 3 and moved.exists()

    db.write_bytes(b"x")
    attempts.clear()

    def denied(self, target):
        attempts.append(1)
        raise PermissionError(13, "denied")
    monkeypatch.setattr(Path, "replace", denied)
    with pytest.raises(PermissionError) as info:
        quarantine_db_files(db)
    assert not isinstance(info.value, dbmod.DatabaseInUseError) and attempts == [1]
