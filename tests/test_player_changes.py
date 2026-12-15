"""D-4 (moum player interop): moum player adds rows to player_changes while moum deck may be
running; moum deck applies them in id order and deletes what it applied or cannot use. Every
database lives in tmp_path."""
import json
import os
import sqlite3
import stat
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from moum_deck.library import db as db_mod
from moum_deck.library import paths
from moum_deck.library import player_changes as pc
from moum_deck.library.db import LibraryStore, open_store
from moum_deck.library.models import Track

NOW = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)
STAMP = "2026-12-15T02:00:00+00:00"


def _add(db: Path, kind: str, rel_path=None, value=None, requested_at: str = STAMP):
    """moum player's agreed SQL: one short transaction on its own connection."""
    c = sqlite3.connect(db, timeout=5.0)
    try:
        c.execute("INSERT INTO player_changes (kind, rel_path, value, requested_at, source) "
                  "VALUES (?, ?, ?, ?, 'player')", (kind, rel_path, value, requested_at))
        c.commit()
    finally:
        c.close()


def _left(db: Path) -> list[tuple]:
    c = sqlite3.connect(db)
    try:
        return c.execute("SELECT kind, rel_path, value FROM player_changes ORDER BY id").fetchall()
    finally:
        c.close()


@pytest.fixture
def lib(tmp_path):
    db = tmp_path / "lib.db"
    store = LibraryStore(db, wal=True)
    for name in ("a", "b", "c"):
        store.upsert_track(Track(id=None, rel_path=str(tmp_path / "Music" / f"{name}.flac"), title=name.upper()))
    yield store, db, tmp_path / "Music"
    store.close()


def _id(store, music, name):
    return store.get_track_by_path(str(music / f"{name}.flac")).id


def test_tables_match_the_agreed_shape(tmp_path):
    db = tmp_path / "lib.db"
    LibraryStore(db).close()
    c = sqlite3.connect(db)
    try:
        cols = [(r[1], r[2], r[3]) for r in c.execute("PRAGMA table_info(player_changes)")]
        assert cols == [("id", "INTEGER", 0), ("kind", "TEXT", 1), ("rel_path", "TEXT", 0),
                        ("value", "TEXT", 0), ("requested_at", "TEXT", 1), ("source", "TEXT", 0)]
        assert c.execute("SELECT name, version FROM deck_capabilities").fetchall() == [("player_changes", 1)]
        pl = {r[1]: r[4] for r in c.execute("PRAGMA table_info(playlists)")}
        assert pl["origin"] == "'deck'" and "origin_key" in pl
        idx = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        assert {"playlists_player_key", "idx_history_track_played"} <= idx
    finally:
        c.close()


def test_rating_applies_and_the_latest_row_wins(lib):
    store, db, music = lib
    tracks = {t.id: t for t in store.all_tracks()}           # the shared objects the UI holds
    a = str(music / "a.flac")
    _add(db, "rating", a, "3")
    _add(db, "rating", a, "5")
    r = pc.apply_all(store, now=NOW)
    assert (r.applied, r.invalid, r.kept) == (2, 0, 0)
    assert store.get_track_by_path(a).rating == 5
    assert tracks[_id(store, music, "a")].rating == 5
    assert r.rating_track_ids == {_id(store, music, "a")}
    assert _left(db) == []


def test_played_is_added_once_with_source_player(lib):
    store, db, music = lib
    a = str(music / "a.flac")
    _add(db, "played", a, "2026-12-14T21:00:00+00:00")
    _add(db, "played", a, "2026-12-14T21:00:00+00:00")       # sent twice
    r = pc.apply_all(store, now=NOW)
    assert r.applied == 2 and r.history_changed
    c = sqlite3.connect(db)
    rows = c.execute("SELECT track_id, played_at, source FROM play_history").fetchall()
    c.close()
    assert rows == [(_id(store, music, "a"), "2026-12-14T21:00:00+00:00", "player")]
    assert store.get_history(sources=("player",)) == [(_id(store, music, "a"), "2026-12-14T21:00:00+00:00")]
    assert store.get_history() == []                         # Recent (deck loads) unchanged


def test_playlist_is_created_renamed_and_replaced_by_key(lib):
    store, db, music = lib
    a, b, c = (str(music / f"{n}.flac") for n in "abc")
    _add(db, "playlist", None, json.dumps({"key": "P1", "name": "Friday", "tracks": [a, b, a, str(music / "gone.flac")]}))
    pc.apply_all(store, now=NOW)
    [p] = store.list_playlists()
    assert (p.name, p.origin) == ("Friday", "player")
    assert p.track_ids == [_id(store, music, "a"), _id(store, music, "b")]   # double and missing left out
    _add(db, "playlist", None, json.dumps({"key": "P1", "name": "Friday late", "tracks": [c, a]}))
    r = pc.apply_all(store, now=NOW)
    assert r.playlists_changed
    [p2] = store.list_playlists()
    assert p2.id == p.id and p2.name == "Friday late"
    assert p2.track_ids == [_id(store, music, "c"), _id(store, music, "a")]
    assert store.playlist_updated_at(p.id) == NOW.isoformat()
    _add(db, "playlist_delete", None, json.dumps({"key": "P1"}))
    pc.apply_all(store, now=NOW)
    assert store.list_playlists() == []


def test_playlist_delete_never_touches_a_deck_playlist(lib):
    store, db, music = lib
    own = store.create_playlist("Mine")
    c = sqlite3.connect(db)
    c.execute("UPDATE playlists SET origin_key = 'P1' WHERE id = ?", (own,))  # same key, but origin deck
    c.commit()
    c.close()
    _add(db, "playlist_delete", None, json.dumps({"key": "P1"}))
    assert pc.apply_all(store, now=NOW).applied == 1
    assert [p.name for p in store.list_playlists()] == ["Mine"]


def test_one_player_playlist_per_key(lib):
    store, db, _music = lib
    store.create_playlist("x")
    c = sqlite3.connect(db)
    c.execute("INSERT INTO playlists (name, created_at, origin, origin_key) VALUES ('A', 'now', 'player', 'K')")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO playlists (name, created_at, origin, origin_key) VALUES ('B', 'now', 'player', 'K')")
    c.close()


@pytest.mark.parametrize("kind,rel,value,requested", [
    ("rating", "a", "6", STAMP),
    ("rating", "a", "3.5", STAMP),
    ("rating", "a", None, STAMP),
    ("played", "a", "yesterday", STAMP),
    ("played", "a", "2026-12-17T00:00:00+00:00", STAMP),       # 2 days ahead
    ("rating", "a", "3", "not a time"),
    ("playlist", None, "{broken", STAMP),
    ("playlist", None, json.dumps({"name": "no key", "tracks": []}), STAMP),
    ("playlist", None, json.dumps({"key": "k", "name": "x", "tracks": "a"}), STAMP),
    ("playlist", None, json.dumps({"key": "k", "name": "x", "tracks": ["x"] * 10_001}), STAMP),
    ("playlist", None, json.dumps({"key": "k", "name": "x", "tracks": ["y" * 1_000_001]}), STAMP),
    ("playlist_delete", None, "[]", STAMP),
])
def test_unusable_rows_are_dropped_and_the_rest_still_applies(lib, kind, rel, value, requested):
    store, db, music = lib
    rel = str(music / f"{rel}.flac") if rel else None
    _add(db, kind, rel, value, requested)
    _add(db, "rating", str(music / "b.flac"), "4")
    r = pc.apply_all(store, now=NOW)
    assert (r.invalid, r.applied) == (1, 1)
    assert store.get_track_by_path(str(music / "b.flac")).rating == 4
    assert _left(db) == []
    assert store.list_playlists() == []


def test_a_row_that_raises_is_rolled_back_alone(lib, monkeypatch):
    store, db, music = lib
    _add(db, "playlist", None, json.dumps({"key": "k", "name": "x", "tracks": [str(music / "a.flac")]}))
    _add(db, "rating", str(music / "b.flac"), "2")
    real = pc.exact_track_id
    calls = []

    def flaky(conn, rel):
        calls.append(rel)
        if rel.endswith("a.flac"):
            raise sqlite3.OperationalError("disk I/O error")
        return real(conn, rel)
    monkeypatch.setattr(pc, "exact_track_id", flaky)
    real_many = pc.PathIndex.lookup_many

    def flaky_many(self, conn, rels):             # a playlist looks its paths up in one go
        if any(r.endswith("a.flac") for r in rels):
            raise sqlite3.OperationalError("disk I/O error")
        return real_many(self, conn, rels)
    monkeypatch.setattr(pc.PathIndex, "lookup_many", flaky_many)
    r = pc.apply_all(store, now=NOW)
    assert (r.invalid, r.applied) == (1, 1)
    assert store.list_playlists() == []           # nothing of the failed row stays
    assert store.get_track_by_path(str(music / "b.flac")).rating == 2


def test_a_track_not_scanned_yet_is_kept_then_applied(lib, tmp_path):
    store, db, music = lib
    d = str(music / "d.flac")
    _add(db, "rating", d, "5")
    _add(db, "played", d, "2026-12-14T20:00:00+00:00")
    r = pc.apply_all(store, now=NOW)
    assert (r.kept, r.applied) == (2, 0)
    assert len(_left(db)) == 2
    store.upsert_track(Track(id=None, rel_path=d, title="D"))     # the deck scanned it
    r = pc.apply_all(store, now=NOW)
    assert (r.kept, r.applied) == (0, 2)
    assert store.get_track_by_path(d).rating == 5
    assert _left(db) == []


def test_kept_rows_expire(lib):
    store, db, music = lib
    old = (NOW - timedelta(days=31)).isoformat()
    _add(db, "rating", str(music / "missing.flac"), "5", old)
    _add(db, "rating", str(music / "missing.flac"), "5", (NOW - timedelta(days=29)).isoformat())
    _add(db, "colour", str(music / "a.flac"), "red", old)            # unknown kind: 90 days
    _add(db, "colour", str(music / "a.flac"), "red", (NOW - timedelta(days=91)).isoformat())
    r = pc.apply_all(store, now=NOW)
    assert (r.expired, r.kept) == (2, 2)
    assert [k for k, _r, _v in _left(db)] == ["rating", "colour"]


def test_batches_move_past_kept_rows(lib, monkeypatch):
    """600 rows that have to stay, then a rating: it is applied in the same pass, and no row is
    read twice."""
    store, db, music = lib
    c = sqlite3.connect(db)
    c.executemany("INSERT INTO player_changes (kind, rel_path, value, requested_at) VALUES ('rating', ?, '1', ?)",
                  [(str(music / f"x{i}.flac"), STAMP) for i in range(600)])
    c.commit()
    c.close()
    _add(db, "rating", str(music / "c.flac"), "4")
    seen = []
    real = pc.apply_batch

    def spy(store_, after_id=0, **kw):
        res = real(store_, after_id, **kw)
        seen.append((after_id, res.last_id, res.full))
        return res
    monkeypatch.setattr(pc, "apply_batch", spy)
    r = pc.apply_all(store, now=NOW)
    assert store.get_track_by_path(str(music / "c.flac")).rating == 4
    assert r.kept == 600 and r.applied == 1
    assert seen[0][0] == 0 and seen[0][2] and seen[1][0] == seen[0][1] and not seen[-1][2]
    assert len(_left(db)) == 600


def test_windows_spelling_of_a_path_is_matched(lib, monkeypatch):
    store, db, music = lib
    monkeypatch.setattr(db_mod, "FOLD_PATHS", True)
    a = store.get_track_by_path(str(music / "a.flac"))
    store.update_track_fields(a.id, rel_path="C:\\Music\\House\\A.flac")
    _add(db, "rating", "c:/music/house/a.FLAC", "2")
    assert pc.apply_all(store, now=NOW).applied == 1
    assert store.get_track(a.id).rating == 2
    monkeypatch.setattr(db_mod, "FOLD_PATHS", False)             # elsewhere: exact only
    _add(db, "rating", "c:/music/house/a.FLAC", "3")
    assert pc.apply_all(store, now=NOW).kept == 1


def test_old_database_gets_the_tables(tmp_path):
    db = tmp_path / "old.db"
    LibraryStore(db).close()
    c = sqlite3.connect(db)
    c.execute("DROP TABLE player_changes")
    c.execute("DROP TABLE deck_capabilities")
    c.execute("DROP INDEX playlists_player_key")
    c.commit()
    c.close()
    s = LibraryStore(db)
    assert s.has_player_changes and s.has_playlist_origin
    s.close()


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can write a read-only file")
def test_read_only_file_without_the_tables_still_opens(tmp_path):
    db = tmp_path / "ro.db"
    LibraryStore(db).close()
    c = sqlite3.connect(db)
    c.execute("DROP TABLE player_changes")
    c.execute("DROP TABLE deck_capabilities")
    c.execute("DROP INDEX idx_history_track_played")
    c.commit()
    c.close()
    os.chmod(db, stat.S_IREAD)
    try:
        s, _ = open_store(db, allow_recreate=False)
        assert not s.has_player_changes
        assert not pc.pending(s) and pc.apply_all(s).applied == 0
        s.close()
    finally:
        os.chmod(db, stat.S_IWRITE | stat.S_IREAD)


def test_rescan_requests_use_the_same_path_matching(tmp_path, monkeypatch):
    from moum_deck.library.scanner import apply_rescan_requests
    db = tmp_path / "lib.db"
    store = LibraryStore(db)
    try:
        monkeypatch.setattr(db_mod, "FOLD_PATHS", True)
        store.upsert_track(Track(id=None, rel_path=str(tmp_path / "A.flac"), title="A"))
        c = sqlite3.connect(db)
        c.execute("INSERT INTO rescan_requests (rel_path, requested_at) VALUES (?, ?)",
                  (str(tmp_path / "a.FLAC").upper(), STAMP))
        c.commit()
        c.close()
        res = apply_rescan_requests(store)
        assert res.missing == 1        # matched the track; its file is not there -> dropped as missing
    finally:
        store.close()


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


def test_main_window_applies_changes_and_guards_player_playlists(qapp, tmp_path):
    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    try:
        store = w.library.stores["local"][0]
        a = str(tmp_path / "a.flac")
        store.upsert_track(Track(id=None, rel_path=a, title="A"))
        w.library.reload_local_after_external_change()
        w._refresh_library_view()
        db = paths.local_library_db_path()
        _add(db, "rating", a, "4")
        _add(db, "playlist", None, json.dumps({"key": "K1", "name": "From player", "tracks": [a]}))
        w._external_watch.tick()                     # the commit is seen -> one pass
        assert _wait(qapp, lambda: not _left(db) and not w._player_changes_running)
        track = next(t for t in w.library_widget.model.tracks if t.rel_path == a)
        assert track.rating == 4
        [p] = [p for p in store.list_playlists() if p.origin == "player"]
        assert any(q.id == p.id for q in w.library_widget._playlists)
        # moum deck does not edit moum player's playlist (it would be overwritten)
        assert w._add_tracks_to_playlist([track], p.id) == 0
        w._on_rename_playlist_requested(p.id, "Renamed")
        assert store.get_playlist(p.id).name == "From player"
        w._on_remove_from_playlist(p.id, [track])
        assert store.get_playlist(p.id).track_ids == [track.id]
        copy = w._on_duplicate_playlist_requested(p.id)
        dup = store.get_playlist(copy)
        assert dup.origin == "deck" and dup.track_ids == [track.id]
    finally:
        _close(w)


# ---- review 9c3ad80: no stall of the window or the store, one path table per pass ----------------
def test_a_pass_does_not_use_the_store_lock_while_moum_player_writes(lib):
    """moum player holds the write lock: the pass waits on its own connection, and the store
    (its lock, its connection) stays free for everyone else the whole time."""
    import threading
    store, db, music = lib
    _add(db, "rating", str(music / "a.flac"), "5")
    player = sqlite3.connect(db, timeout=5.0, isolation_level=None)
    player.execute("BEGIN IMMEDIATE")                       # moum player writing
    done = threading.Event()
    out = {}
    t = threading.Thread(target=lambda: (out.setdefault("r", pc.apply_all(store, now=NOW)), done.set()))
    t.start()
    time.sleep(0.3)
    started = time.monotonic()
    store.list_playlists()                                  # the store's lock is free
    store.get_track_by_path(str(music / "b.flac"))
    assert time.monotonic() - started < 0.2
    assert not done.is_set()                                # the pass is still waiting
    player.execute("COMMIT")
    player.close()
    assert done.wait(10)
    t.join()
    assert out["r"].applied == 1 and store.get_track_by_path(str(music / "a.flac")).rating == 5


def test_the_windows_fold_of_the_track_paths_is_built_once_per_pass(lib, monkeypatch):
    store, db, music = lib
    monkeypatch.setattr(db_mod, "FOLD_PATHS", True)
    for i in range(200):
        store.upsert_track(Track(id=None, rel_path=f"C:\\Music\\T{i}.flac", title=str(i)))
    calls = []
    real = pc.fold_path
    monkeypatch.setattr(pc, "fold_path", lambda p: (calls.append(p), real(p))[1])
    missing = [f"D:/nowhere/{i}.flac" for i in range(300)]
    _add(db, "playlist", None, json.dumps({"key": "k", "name": "x", "tracks": missing + ["c:/music/t5.FLAC"]}))
    for i in range(50):
        _add(db, "rating", f"c:/music/t{i}.flac", "3")         # the other spelling: every row folds
    r = pc.apply_all(store, now=NOW)
    assert r.applied == 51
    tracks = 203
    assert len(calls) <= tracks + 301 + 50                  # one table, then one fold per path
    [p] = [p for p in store.list_playlists() if p.origin == "player"]
    assert p.track_ids == [store.get_track_by_path("C:\\Music\\T5.flac").id]
    assert store.get_track_by_path("C:\\Music\\T7.flac").rating == 3


def test_our_own_commit_is_not_taken_for_an_outside_change(lib):
    store, db, music = lib
    assert not store.poll_external_change()
    _add(db, "rating", str(music / "a.flac"), "4")
    assert store.poll_external_change()                     # moum player's commit is seen
    r = pc.apply_all(store, now=NOW)
    assert r.applied == 1 and r.own_commit_absorbed
    assert not store.poll_external_change()                 # ours is not (no full reload)
    _add(db, "rating", str(music / "b.flac"), "1")
    assert store.poll_external_change()


def test_a_waiting_outside_change_is_still_reported_after_a_pass(lib):
    store, db, music = lib
    store.poll_external_change()
    _add(db, "rating", str(music / "a.flac"), "4")          # not polled yet
    r = pc.apply_all(store, now=NOW)
    assert r.applied == 1 and not r.own_commit_absorbed
    assert store.poll_external_change()                     # the earlier change is not lost


def test_played_times_are_kept_in_one_spelling(lib):
    store, db, music = lib
    a = str(music / "a.flac")
    _add(db, "played", a, "2026-12-15T02:30:00Z")
    _add(db, "played", a, "2026-12-15T11:30:00+09:00")      # the same moment
    _add(db, "played", a, "2026-12-15T02:40:00+00:00")
    r = pc.apply_all(store, now=NOW)
    assert r.applied == 3
    c = sqlite3.connect(db)
    try:
        rows = [r[0] for r in c.execute("SELECT played_at FROM play_history ORDER BY played_at")]
    finally:
        c.close()
    assert rows == ["2026-12-15T02:30:00+00:00", "2026-12-15T02:40:00+00:00"]


def test_a_row_requested_far_in_the_future_is_dropped(lib):
    store, db, music = lib
    _add(db, "some_new_kind", None, "x", requested_at="2030-01-01T00:00:00+00:00")
    r = pc.apply_all(store, now=NOW)
    assert r.invalid == 1 and not _left(db)


def test_a_batch_stops_after_its_time_and_the_next_one_goes_on(lib):
    store, db, music = lib
    for name in ("a", "b", "c"):
        _add(db, "rating", str(music / f"{name}.flac"), "2")
    first = pc.apply_batch(store, 0, now=NOW, seconds=0.0)
    assert first.applied == 1 and first.full                # one row, then the time was up
    assert len(_left(db)) == 2
    rest = pc.apply_all(store, now=NOW)
    assert rest.applied == 2 and not _left(db)


def test_main_window_stays_responsive_while_moum_player_writes(qapp, tmp_path):
    """The pass runs off the window's thread: while moum player holds the write lock for a
    second and a half the event loop keeps turning, then the change shows."""
    from PySide6.QtCore import QTimer

    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    player = None
    try:
        store = w.library.stores["local"][0]
        a = str(tmp_path / "a.flac")
        store.upsert_track(Track(id=None, rel_path=a, title="A"))
        w.library.reload_local_after_external_change()
        w._refresh_library_view()
        db = paths.local_library_db_path()
        _add(db, "rating", a, "3")
        w._external_watch.tick()
        _wait(qapp, lambda: not w._player_changes_running)
        _add(db, "rating", a, "5")
        player = sqlite3.connect(db, timeout=5.0, isolation_level=None)
        player.execute("BEGIN IMMEDIATE")
        ticks = []
        timer = QTimer()
        timer.timeout.connect(lambda: ticks.append(time.monotonic()))
        timer.start(10)
        w._player_changes_due = True
        w._start_player_changes()
        assert w._player_changes_running
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            qapp.processEvents()
            time.sleep(0.005)
        player.execute("COMMIT")
        player.close()
        player = None
        assert _wait(qapp, lambda: not w._player_changes_running and not _left(db))
        timer.stop()
        gaps = [b - a_ for a_, b in zip(ticks, ticks[1:])]
        assert len(ticks) > 50 and max(gaps) < 0.3
        track = next(t for t in w.library_widget.model.tracks if t.rel_path == a)
        assert track.rating == 5
    finally:
        if player is not None:
            player.execute("ROLLBACK")
            player.close()
        _close(w)


def _many_ratings(store, db, music, n):
    c = sqlite3.connect(db, timeout=5.0)
    try:
        c.execute("BEGIN")
        c.executemany("INSERT INTO tracks (rel_path, title, added_at) VALUES (?, ?, ?)",
                      [(str(music / f"m{i}.flac"), f"m{i}", "2026-01-01") for i in range(n)])
        c.executemany("INSERT INTO player_changes (kind, rel_path, value, requested_at, source) "
                      "VALUES ('rating', ?, '3', ?, 'player')",
                      [(str(music / f"m{i}.flac"), STAMP) for i in range(n)])
        c.commit()
    finally:
        c.close()
    store.poll_external_change()


def test_a_deck_write_gets_in_between_the_batches_of_a_long_pass(lib, monkeypatch):
    """A big hand-over runs batch after batch; each batch lets go of the write lock for a
    moment, so moum deck's own write (a grid, a history row) waits for one batch, not the pass."""
    import threading
    store, db, music = lib
    _many_ratings(store, db, music, 1500)
    real = pc._apply_row

    def slow_row(*a, **kw):                    # a busy machine: every batch holds the write
        time.sleep(0.002)                      # lock for its whole BATCH_SECONDS
        return real(*a, **kw)
    monkeypatch.setattr(pc, "_apply_row", slow_row)
    a_id = _id(store, music, "a")
    out, waits = {}, []
    t = threading.Thread(target=lambda: out.setdefault("r", pc.apply_all(store, now=NOW, limit=50,
                                                                         refresh_cache=False)))
    t.start()
    time.sleep(0.1)
    while t.is_alive() and len(waits) < 8:
        started = time.monotonic()
        store.update_track_fields(a_id, comment=str(started))
        waits.append(time.monotonic() - started)
        time.sleep(0.02)
    t.join(60)
    assert out["r"].applied == 1500
    assert max(waits) < 0.5, waits             # one batch at most, never the whole pass
    assert len(waits) >= 4                     # the pass was long enough to measure


def test_our_commit_never_waits_for_the_store_lock_while_holding_the_write_lock(lib, monkeypatch):
    """moum deck's own writes hold the store's lock while they wait for the write lock; a pass
    that held the write lock while it waited for the store's lock would make them wait twice."""
    store, db, music = lib
    _add(db, "rating", str(music / "a.flac"), "5")
    store.poll_external_change()
    real = store._lock
    seen = []

    def write_lock_free() -> bool:
        probe = sqlite3.connect(db, timeout=0, isolation_level=None)
        try:
            probe.execute("BEGIN IMMEDIATE")
            probe.execute("ROLLBACK")
            return True
        except sqlite3.OperationalError:
            return False
        finally:
            probe.close()

    class Watch:
        def acquire(self, *a, **kw):
            seen.append(write_lock_free())
            return real.acquire(*a, **kw)

        def release(self):
            real.release()

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *exc):
            self.release()
    monkeypatch.setattr(store, "_lock", Watch())
    r = pc.apply_all(store, now=NOW, refresh_cache=False)
    monkeypatch.setattr(store, "_lock", real)
    assert r.applied == 1 and r.own_commit_absorbed
    assert seen and all(seen), seen


def test_a_commit_right_after_ours_is_not_absorbed(lib, monkeypatch):
    """moum player commits after our commit but before we tell the poll: the poll must still
    see that commit (a full reload), so ours is not absorbed."""
    import sys
    store, db, music = lib
    _add(db, "rating", str(music / "a.flac"), "5")
    store.poll_external_change()
    real = store._lock
    done = []

    class Sneak:
        def acquire(self, *a, **kw):
            if not done and sys._getframe(1).f_code.co_name == "commit_side_write":
                done.append(1)
                _add(db, "rating", str(music / "b.flac"), "2")     # lands between the two
            return real.acquire(*a, **kw)

        def release(self):
            real.release()

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *exc):
            self.release()
    monkeypatch.setattr(store, "_lock", Sneak())
    r = pc.apply_all(store, now=NOW, refresh_cache=False)
    monkeypatch.setattr(store, "_lock", real)
    assert done and r.applied == 1
    assert not r.own_commit_absorbed
    assert store.poll_external_change()                     # moum player's row is seen


@pytest.mark.parametrize("player", [True, False])
def test_deleting_a_player_playlist_says_it_comes_back(qtbot, monkeypatch, player):
    """moum player sends its playlist again whole, so a delete here is undone later: the
    question says so and where to delete it for good, and keeps it unless told otherwise."""
    from PySide6.QtWidgets import QMessageBox

    from moum_deck.ui.i18n import tr
    from moum_deck.ui.library_widget import LibraryWidget
    w = LibraryWidget(["1", "2"])
    qtbot.addWidget(w)
    asked, deleted = [], []
    w.delete_playlist_requested.connect(deleted.append)
    monkeypatch.setattr(w, "_exec_menu", lambda menu, pos: next(
        x for x in menu.actions() if x.text() == tr("Delete")))

    def answer(parent, title, text, *rest):
        asked.append((text, rest))
        return QMessageBox.Yes if len(asked) > 1 else QMessageBox.No
    monkeypatch.setattr(QMessageBox, "question", answer)
    w._playlist_context(7, "Friday set", w.mapToGlobal(w.rect().center()), player)
    w._playlist_context(7, "Friday set", w.mapToGlobal(w.rect().center()), player)
    assert deleted == [7]                                   # No keeps it, Yes deletes it
    text, rest = asked[0]
    if player:
        assert "Friday set" in text and "moum player" in text
        assert rest and rest[-1] == QMessageBox.No          # the safe answer is the default
    else:
        assert "moum player" not in text


# ---- D-4 follow-ups 2 -----------------------------------------------------------------------------
def test_a_pass_rests_between_batches_only_while_a_write_is_waiting(lib, monkeypatch):
    store, db, music = lib
    _many_ratings(store, db, music, 400)
    started = time.monotonic()
    r = pc.apply_all(store, now=NOW, limit=50, refresh_cache=False, pause=0.2)
    alone = time.monotonic() - started
    assert r.applied == 400
    assert alone < 0.2 * 4, alone              # 8 batches: no 0.2 s rest after each of them
    _many_ratings(store, db, music, 0)
    c = sqlite3.connect(db)
    c.executemany("INSERT INTO player_changes (kind, rel_path, value, requested_at, source) VALUES ('rating', ?, '2', ?, 'player')",
                  [(str(music / f"m{i}.flac"), STAMP) for i in range(150)])
    c.commit()
    c.close()
    monkeypatch.setattr(type(store), "writers_waiting", property(lambda self: 1))   # a writer is always waiting
    started = time.monotonic()
    r = pc.apply_all(store, now=NOW, limit=50, refresh_cache=False, pause=0.2)
    assert r.applied == 150 and time.monotonic() - started >= 0.2 * 2


def test_the_store_counts_the_writes_in_flight(lib):
    store, _, _ = lib
    assert store.writers_waiting == 0
    with store._cursor():
        assert store.writers_waiting == 1
    with store.immediate_transaction():
        assert store.writers_waiting == 1
    assert store.writers_waiting == 0


def test_a_folder_scan_write_is_counted_as_a_writer_too(lib, monkeypatch):
    from moum_deck.library import db as dbmod

    store, _, _ = lib
    seen = []
    real = type(store)._upsert_statement
    monkeypatch.setattr(type(store), "_upsert_statement",
                        lambda self, t: (seen.append(self.writers_waiting), real(self, t))[1])
    track = store.get_track_by_path(store.all_tracks()[0].rel_path) if hasattr(store, "all_tracks") else None
    assert track is not None
    store.write_scanned([(track, 1.0)])
    assert seen and all(n == 1 for n in seen)
    assert store.writers_waiting == 0


def test_a_big_playlist_is_looked_up_before_the_write_lock(lib, monkeypatch):
    store, db, music = lib
    names = [str(music / f"{n}.flac") for n in "abc"] * 100 + [str(music / "gone.flac")]
    seen = []
    real = pc.PathIndex.lookup_many

    def spy(self, conn, rel_paths):
        seen.append(conn.connection.in_transaction)
        return real(self, conn, rel_paths)
    monkeypatch.setattr(pc.PathIndex, "lookup_many", spy)
    _add(db, "playlist", None, json.dumps({"key": "BIG", "name": "Big", "tracks": names}))
    r = pc.apply_all(store, now=NOW)
    assert r.applied == 1 and seen == [False]               # looked up outside the write transaction
    c = sqlite3.connect(db)
    ids = [x[0] for x in c.execute("SELECT track_id FROM playlist_tracks ORDER BY position")]
    c.close()
    assert ids == [_id(store, music, n) for n in "abc"]     # the track the deck lacks is left out


def test_a_pass_hears_a_stop_while_moum_player_holds_the_write_lock(lib):
    import threading
    store, db, music = lib
    _add(db, "rating", str(music / "a.flac"), "4")
    player = sqlite3.connect(db, timeout=5.0, isolation_level=None)
    player.execute("BEGIN IMMEDIATE")
    stop = threading.Event()
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", pc.apply_all(store, now=NOW, should_stop=stop.is_set,
                                                                         refresh_cache=False)))
    t.start()
    try:
        time.sleep(0.4)
        stop.set()
        started = time.monotonic()
        t.join(3)
        assert not t.is_alive() and time.monotonic() - started < 1.0   # not after the whole 5 s busy wait
    finally:
        player.execute("ROLLBACK")
        player.close()
        t.join(10)
    assert out["r"].applied == 0 and _left(db)             # nothing applied, the row is still there


def test_a_job_that_ends_after_the_store_closed_changes_nothing(qapp):
    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    try:
        w.library.stores["local"][0].close()
        w._job_kind = "scan"
        w._player_changes_due = False
        w._on_job_finished("scan", None)        # the window is closing: returns at the top
        assert w._job_kind == "scan" and not w._player_changes_due
    finally:
        _close(w)
