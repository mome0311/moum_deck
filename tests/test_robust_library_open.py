"""Upgrade paths / damaged files for the library database (local + USB): opening must never
crash, an old schema is migrated in place with the data kept, a damaged file is moved aside."""
import sqlite3

import pytest

from moum_deck.library import db as dbmod
from moum_deck.library import paths
from moum_deck.library.db import LibraryOpenError, LibraryStore, open_store
from moum_deck.library.manager import LibraryManager
from moum_deck.library import sources as library_sources

V1_SCHEMA = """
CREATE TABLE tracks (id INTEGER PRIMARY KEY AUTOINCREMENT, rel_path TEXT UNIQUE NOT NULL,
  title TEXT DEFAULT '', artist TEXT DEFAULT '', album TEXT DEFAULT '', genre TEXT DEFAULT '',
  year INTEGER, duration_sec REAL DEFAULT 0, bpm REAL, musical_key TEXT DEFAULT '',
  rating INTEGER DEFAULT 0, comment TEXT DEFAULT '', added_at TEXT NOT NULL,
  file_format TEXT DEFAULT '', bitrate INTEGER, has_artwork INTEGER DEFAULT 0);
CREATE TABLE cue_points (id INTEGER PRIMARY KEY AUTOINCREMENT,
  track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE, idx INTEGER NOT NULL,
  position_sec REAL NOT NULL, color TEXT DEFAULT '#3B82F6', name TEXT DEFAULT '', UNIQUE(track_id, idx));
CREATE TABLE loops (id INTEGER PRIMARY KEY AUTOINCREMENT,
  track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
  start_sec REAL NOT NULL, end_sec REAL NOT NULL, name TEXT DEFAULT '');
CREATE TABLE beatgrid (track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
  bpm REAL NOT NULL, first_beat_sec REAL NOT NULL);
CREATE TABLE waveform_cache (track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
  bucket_size INTEGER NOT NULL, samplerate INTEGER NOT NULL, peaks BLOB NOT NULL);
CREATE TABLE playlists (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE playlist_tracks (playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
  track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE, position INTEGER NOT NULL,
  PRIMARY KEY (playlist_id, track_id));
CREATE TABLE play_history (id INTEGER PRIMARY KEY AUTOINCREMENT,
  track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE, played_at TEXT NOT NULL);
"""


def make_v1_db(path, n=3):
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.executescript(V1_SCHEMA)
    for i in range(n):
        c.execute("INSERT INTO tracks (rel_path, title, artist, added_at, bpm) VALUES (?,?,?,?,?)",
                  (f"C:/Music/t{i}.mp3", f"T{i}", "A", "2025-01-01T00:00:00+00:00", 120.0 + i))
        c.execute("INSERT INTO cue_points (track_id, idx, position_sec) VALUES (?,?,?)", (i + 1, 0, 1.5))
        c.execute("INSERT INTO beatgrid (track_id, bpm, first_beat_sec) VALUES (?,?,?)", (i + 1, 120.0, 0.1))
        c.execute("INSERT INTO play_history (track_id, played_at) VALUES (?,?)", (i + 1, "2025-02-01T00:00:00+00:00"))
    c.execute("INSERT INTO playlists (name, created_at) VALUES ('mix', '2025-01-01')")
    c.executemany("INSERT INTO playlist_tracks VALUES (1,?,?)", [(1, 0), (2, 1)])
    c.commit()
    c.close()


def test_v1_db_migrates_in_place_and_keeps_data(tmp_path):
    p = tmp_path / "old.db"
    make_v1_db(p)
    store = LibraryStore(p)
    tracks = store.all_tracks()
    assert [t.title for t in tracks] == ["T0", "T1", "T2"]
    assert store.get_cue_points(1)[0].position_sec == 1.5
    g = store.get_beatgrid(1)
    assert g.bpm == 120.0 and g.analysis_version == 1          # old grid => re-analysed on next load
    assert [t.id for t in store.get_playlist_tracks(1)] == [1, 2]
    assert store.get_history()
    store.update_track_fields(1, track_number=4)
    assert store.get_track(1).track_number == 4
    assert store.get_meta("tag_schema", "0") == "0"            # => one background re-tag pass
    # source list is derived from the old rows
    assert library_sources.ensure_sources(store, ["C:/Music"], "") is True
    store.close()
    # re-open: nothing lost, no second migration error
    again = LibraryStore(p)
    assert again.track_count() == 3 and not again.newer_schema
    again.close()


def test_v1_db_through_manager(tmp_path):
    make_v1_db(paths.local_library_db_path())
    m = LibraryManager()
    assert len(m.browse().rows) == 3
    assert m.take_problems() == []
    m.close_all()


@pytest.mark.parametrize("content", [b"", b"this is not sqlite at all" * 100, b"SQLite format 3\x00" + b"\xff" * 4096,
                                     bytes(range(256)) * 40])
def test_corrupt_local_db_is_moved_aside_and_recreated(tmp_path, content):
    db = paths.local_library_db_path()
    db.write_bytes(content)
    m = LibraryManager()
    store, _ = m.stores["local"]
    assert store.track_count() == 0 and not store.in_memory
    store.upsert_track(dbmod.Track(id=None, rel_path="x.wav", title="x"))
    assert [p.name for p in db.parent.glob("local_library.db.corrupt-*")] or content == b""
    m.close_all()


def test_truncated_real_db_recovers(tmp_path):
    db = paths.local_library_db_path()
    s = LibraryStore(db)
    for i in range(300):
        s.upsert_track(dbmod.Track(id=None, rel_path=f"/m/{i}.wav", title=f"t{i}" * 20))
    s.close()
    data = db.read_bytes()
    db.write_bytes(data[: len(data) // 2 + 123])        # half a file
    m = LibraryManager()                                 # must not raise
    store, _ = m.stores["local"]
    try:
        store.all_tracks()
    except sqlite3.DatabaseError:
        pass                                             # a half-written file may open yet fail later
    m.close_all()


def test_locked_db_falls_back_to_memory(tmp_path):
    db = paths.local_library_db_path()
    LibraryStore(db).close()
    blocker = sqlite3.connect(db)
    blocker.execute("BEGIN EXCLUSIVE")
    try:
        store, problem = open_store(db)
        assert problem and store.in_memory          # app starts; this session is not persisted
        store.upsert_track(dbmod.Track(id=None, rel_path="x.wav", title="x"))
        store.close()
    finally:
        blocker.rollback()
        blocker.close()


def test_unopenable_path_falls_back_to_memory(tmp_path):
    blocked = tmp_path / "file_not_dir"
    blocked.write_text("x")
    store, problem = open_store(blocked / "sub" / "lib.db")     # parent is a file => cannot be created
    assert problem and store.in_memory


def test_newer_db_opens_and_is_flagged(tmp_path):
    p = tmp_path / "new.db"
    LibraryStore(p).close()
    c = sqlite3.connect(p)
    c.execute("ALTER TABLE tracks ADD COLUMN future_col TEXT")
    c.execute("ALTER TABLE beatgrid ADD COLUMN future_grid REAL")
    c.execute("INSERT INTO tracks (rel_path, added_at, future_col) VALUES ('a.wav', 'x', 'f')")
    c.execute("INSERT INTO meta VALUES ('tag_schema', '99')")
    c.execute("PRAGMA user_version = 7")
    c.commit()
    c.close()
    s = LibraryStore(p)
    assert s.newer_schema
    assert s.track_count() == 1 and s.all_tracks()[0].rel_path == "a.wav"
    s.upsert_track(dbmod.Track(id=None, rel_path="b.wav", title="b"))
    s.close()
    c = sqlite3.connect(p)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 7      # not downgraded
    c.close()


def test_usb_store_old_corrupt_newer(tmp_path):
    usb_old, usb_bad, usb_new = (tmp_path / n for n in ("old", "bad", "new"))
    make_v1_db(paths.usb_store_db_path(usb_old))
    bad = paths.usb_store_db_path(usb_bad)
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"garbage" * 1000)
    LibraryStore(paths.usb_store_db_path(usb_new)).close()
    c = sqlite3.connect(paths.usb_store_db_path(usb_new))
    c.execute("PRAGMA user_version = 9")
    c.commit()
    c.close()

    m = LibraryManager()
    m.add_usb_store(str(usb_old))
    assert m.stores[str(usb_old)][0].track_count() == 3
    with pytest.raises(LibraryOpenError):
        m.add_usb_store(str(usb_bad))
    assert bad.read_bytes() == b"garbage" * 1000        # the drive's file was NOT touched/replaced
    assert str(usb_bad) not in m.stores
    m.add_usb_store(str(usb_new))
    assert ("newer", str(usb_new), "") in m.take_problems()
    m.close_all()


def test_readonly_usb_db_current_version_opens(tmp_path):
    root = tmp_path / "ro"
    db = paths.usb_store_db_path(root)
    s = LibraryStore(db)
    s.upsert_track(dbmod.Track(id=None, rel_path="a.wav", title="a"))
    s.close()
    import os, stat
    os.chmod(db, stat.S_IREAD)
    try:
        try:
            s2, _ = open_store(db, allow_recreate=False)
        except LibraryOpenError:
            pytest.fail("a write-protected but current-version drive must still be readable")
        assert s2.track_count() == 1
        s2.close()
    finally:
        os.chmod(db, stat.S_IWRITE | stat.S_IREAD)
