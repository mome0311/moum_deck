"""The agreement with moum player (R6): what moum player reads from / writes to moum deck's
databases. moum player cannot see a change on this side, so each point is pinned here.

If one of these tests fails, a change here breaks (or changes) moum player:
  1. decide with moum player first (docs/PJ_moum_player_*),
  2. update the test,
  3. add a line to CHANGELOG.md marked "moum player に影響".

Points: (1) the USB store's place and schema (moum player builds its USB stores from the PC
database's CREATE statements), (2) meta.tag_schema, (3) how rel_path is written, (4) what
cue_points / loops / beatgrid mean, (5) library_sources kind='folder' and path normalisation,
(R1) the lock file, (R2) rescan_requests, (R4 case A) moum player re-pointing a moved file,
(D-4) player_changes / deck_capabilities / playlists.origin (tests/test_player_changes.py).
Every database lives in tmp_path."""
import os
import sqlite3
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from moum_deck.audio.deck import MAX_HOT_CUES, Deck
from moum_deck.library import paths
from moum_deck.library import sources as src
from moum_deck.library.db import SCHEMA_VERSION, LibraryStore, open_store
from moum_deck.library.models import BeatGridRecord, CuePointRecord, LoopRecord, Track
from moum_deck.library.scanner import needs_retag, scan_folder
from moum_deck.library.tags import TAG_SCHEMA_VERSION

# ---- (1) schema -------------------------------------------------------------------------------
# Every table and its columns, in order. moum player copies the CREATE statements, reads tracks /
# cue_points / loops / beatgrid / playlists, and writes only what the agreement allows.
SCHEMA_COLUMNS = {
    "deck_capabilities": ["name", "version"],
    "beatgrid": ["track_id", "bpm", "first_beat_sec", "analysis_version", "analysed_bpm", "analysed_first_beat_sec"],
    "cue_points": ["id", "track_id", "idx", "position_sec", "color", "name"],
    "library_sources": ["id", "kind", "path", "last_scanned"],
    "loops": ["id", "track_id", "start_sec", "end_sec", "name"],
    "meta": ["key", "value"],
    "play_history": ["id", "track_id", "played_at", "source"],
    "playlist_tracks": ["playlist_id", "track_id", "position"],
    "player_changes": ["id", "kind", "rel_path", "value", "requested_at", "source"],
    "playlists": ["id", "name", "created_at", "updated_at", "origin", "origin_key"],
    "rescan_requests": ["rel_path", "requested_at", "source"],
    "scan_state": ["rel_path", "mtime"],
    "source_tracks": ["source_id", "track_id"],
    "tracks": ["id", "rel_path", "title", "artist", "album", "genre", "year", "duration_sec", "bpm", "musical_key",
               "rating", "comment", "added_at", "file_format", "bitrate", "has_artwork", "track_number",
               "disc_number", "file_added_at", "album_artist", "label", "catalog_no"],
    "waveform_cache": ["track_id", "bucket_size", "samplerate", "peaks"],
}


def _schema(db: Path) -> dict[str, list[str]]:
    c = sqlite3.connect(db)
    try:
        names = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {n: [r[1] for r in c.execute(f"PRAGMA table_info({n})")] for n in names}
    finally:
        c.close()


def _create_statements(db: Path) -> list[str]:
    c = sqlite3.connect(db)
    try:
        return [r[0] for r in c.execute(
            "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
            "ORDER BY type DESC, name")]            # tables before indexes
    finally:
        c.close()


def _wav(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sr = 8000
    t = np.arange(sr // 2) / sr
    sf.write(str(path), (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), sr)
    return path


def test_1_schema_is_pinned(tmp_path):
    db = tmp_path / "lib.db"
    LibraryStore(db).close()
    assert _schema(db) == SCHEMA_COLUMNS
    assert SCHEMA_VERSION == 1                      # moum player never writes user_version


def test_1_usb_store_location():
    root = Path("E:/") if os.name == "nt" else Path("/Volumes/STICK")
    assert paths.usb_store_db_path(root) == root / ".moum_deck" / "library.db"
    assert (paths.USB_STORE_DIRNAME, paths.USB_DB_FILENAME) == (".moum_deck", "library.db")


def test_1_a_store_built_from_the_copied_create_statements_opens_as_usb(tmp_path):
    """What moum player's USB export does: copy the PC database's CREATE statements into a
    new file (no user_version), fill tracks, then moum deck opens it from the stick."""
    pc = tmp_path / "pc.db"
    LibraryStore(pc).close()
    stick = tmp_path / "stick"
    usb_db = paths.usb_store_db_path(stick)
    usb_db.parent.mkdir(parents=True)
    c = sqlite3.connect(usb_db)
    for sql in _create_statements(pc):
        c.execute(sql)
    c.execute("INSERT INTO tracks (rel_path, title, added_at, album_artist) VALUES (?, 'T', '2026-01-01', 'AA')",
              (str(Path("Music") / "t.wav"),))
    c.execute("INSERT INTO meta (key, value) VALUES ('tag_schema', ?)", (str(TAG_SCHEMA_VERSION),))
    c.commit()
    c.close()
    store, problem = open_store(usb_db, allow_recreate=False)
    assert problem == "" and not store.newer_schema and not store.in_memory
    (t,) = store.all_tracks()
    assert (t.title, t.album_artist) == ("T", "AA")
    assert not needs_retag(store)
    store.close()
    assert _schema(usb_db) == SCHEMA_COLUMNS        # nothing for moum deck to add


# ---- (2) meta.tag_schema ----------------------------------------------------------------------
def test_2_tag_schema_meaning(tmp_path):
    """meta 'tag_schema' = the TAG_SCHEMA_VERSION whose tag reader filled the rows. Lower (or
    missing) -> moum deck re-reads every file once. moum player writes moum deck's current value
    into the USB stores it builds so that does not happen."""
    assert TAG_SCHEMA_VERSION == 4                  # changing it: CHANGELOG "moum player に影響"
    s = LibraryStore(tmp_path / "lib.db")
    s.upsert_track(Track(id=None, rel_path="/m/a.wav", title="a"))
    assert needs_retag(s)                            # missing = 0
    s.set_meta("tag_schema", str(TAG_SCHEMA_VERSION - 1))
    assert needs_retag(s)
    s.set_meta("tag_schema", str(TAG_SCHEMA_VERSION))
    assert not needs_retag(s)
    s.close()


def test_2_a_fresh_scan_records_the_tag_schema(tmp_path):
    _wav(tmp_path / "Music" / "a.wav")
    s = LibraryStore(tmp_path / "lib.db")
    scan_folder(s, tmp_path / "Music", None)
    assert s.get_meta("tag_schema") == str(TAG_SCHEMA_VERSION)
    s.close()


# ---- (3) rel_path -----------------------------------------------------------------------------
def test_3_rel_path_local_is_absolute_usb_is_relative_to_the_drive(tmp_path):
    a = _wav(tmp_path / "Music" / "Album" / "a.wav")
    local = LibraryStore(tmp_path / "local.db")
    scan_folder(local, tmp_path / "Music", None)
    assert [t.rel_path for t in local.all_tracks()] == [str(a)]
    local.close()

    usb = LibraryStore(tmp_path / "usb.db")
    scan_folder(usb, tmp_path / "Music", store_root=tmp_path)
    assert [t.rel_path for t in usb.all_tracks()] == [str(a.relative_to(tmp_path))]   # OS separators
    usb.close()
    assert paths.track_file_path(tmp_path, str(a.relative_to(tmp_path))) == a
    assert paths.track_file_path(None, str(a)) == a


# ---- (4) cue points, loops, grid --------------------------------------------------------------
def test_4_cue_points_loops_and_grid(tmp_path):
    """cue_points.idx = the hot cue / pad number 1..8 (no memory cues), color '#rrggbb', name
    free text; position / start / end in seconds from the file start. beatgrid: bpm and
    first_beat_sec are what moum deck plays with (edited grid); analysed_* hold the analysis
    when the user edited it, NULL otherwise."""
    assert MAX_HOT_CUES == 8
    assert all(c.startswith("#") and len(c) == 7 for c in Deck.HOTCUE_COLORS)
    s = LibraryStore(tmp_path / "lib.db")
    tid = s.upsert_track(Track(id=None, rel_path="/m/a.wav", title="a"))
    s.set_cue_points(tid, [CuePointRecord(index=1, position_sec=0.5, color="#ff6a1a", name="intro"),
                           CuePointRecord(index=8, position_sec=90.25, color="#2f6bff", name="")])
    s.set_loops(tid, [LoopRecord(start_sec=16.0, end_sec=24.0, name="L")])
    s.set_beatgrid(tid, BeatGridRecord(bpm=128.0, first_beat_sec=0.12, analysis_version=5,
                                       analysed_bpm=127.9, analysed_first_beat_sec=0.1))
    c = sqlite3.connect(s.db_path)
    assert c.execute("SELECT idx, position_sec, color, name FROM cue_points WHERE track_id = ? ORDER BY idx",
                     (tid,)).fetchall() == [(1, 0.5, "#ff6a1a", "intro"), (8, 90.25, "#2f6bff", "")]
    assert c.execute("SELECT start_sec, end_sec, name FROM loops WHERE track_id = ?", (tid,)).fetchall() == \
        [(16.0, 24.0, "L")]
    assert c.execute("SELECT bpm, first_beat_sec, analysed_bpm, analysed_first_beat_sec FROM beatgrid "
                     "WHERE track_id = ?", (tid,)).fetchone() == (128.0, 0.12, 127.9, 0.1)
    c.close()
    s.close()


# ---- (5) library_sources ----------------------------------------------------------------------
def test_5_folder_sources_and_path_normalisation(tmp_path):
    assert src.KIND_FOLDER == "folder"
    assert src._norm(r"C:/Music/Sub/") == os.path.normcase(os.path.normpath(r"C:/Music/Sub/"))
    s = LibraryStore(tmp_path / "lib.db")
    sid = src.record_folder(s, tmp_path / "Music")
    c = sqlite3.connect(s.db_path)
    c.execute("INSERT OR IGNORE INTO library_sources (kind, path) VALUES ('folder', ?)",
              (src._norm(str(tmp_path / "Music")),))
    c.commit()
    c.close()
    assert src.find_folder_source(s, src._norm(str(tmp_path / "Music")))["id"] == sid
    s.close()


# ---- R1: lock file ----------------------------------------------------------------------------
def test_r1_lock_file_name():
    from moum_deck import instance_lock
    assert instance_lock.LOCK_FILENAME == "moum_deck.lock"
    assert instance_lock.lock_path() == paths.app_data_dir() / "moum_deck.lock"


# ---- R2: rescan_requests ----------------------------------------------------------------------
def test_r2_rescan_request_sql(tmp_path):
    db = tmp_path / "lib.db"
    s = LibraryStore(db, wal=True)
    c = sqlite3.connect(db, timeout=5.0)
    c.execute("INSERT OR REPLACE INTO rescan_requests (rel_path, requested_at, source) VALUES (?, ?, 'player')",
              ("C:/Music/a.mp3", "2026-11-14T00:00:00+00:00"))
    c.execute("INSERT OR REPLACE INTO rescan_requests (rel_path, requested_at) VALUES (?, ?)",
              ("C:/Music/a.mp3", "2026-11-14T00:00:01+00:00"))       # source defaults to 'player'
    c.commit()
    assert c.execute("SELECT * FROM rescan_requests").fetchall() == \
        [("C:/Music/a.mp3", "2026-11-14T00:00:01+00:00", "player")]
    c.close()
    assert s.pending_rescan_requests() == [("C:/Music/a.mp3", "2026-11-14T00:00:01+00:00")]
    s.close()


# ---- R4 case A: moum player re-points a moved file ---------------------------------------------
RELINK_SQL = """
UPDATE tracks SET rel_path = :new WHERE id = :id AND rel_path = :old
  AND NOT EXISTS (SELECT 1 FROM tracks WHERE rel_path = :new)
"""
RELINK_SCAN_STATE_SQL = """
UPDATE scan_state SET rel_path = :new WHERE rel_path = :old
  AND NOT EXISTS (SELECT 1 FROM scan_state WHERE rel_path = :new)
"""


def _relink(db: Path, track_id: int, old: str, new: str) -> int:
    """moum player's sync (moum deck closed, after its backup): one transaction."""
    c = sqlite3.connect(db, timeout=5.0)
    try:
        with c:
            n = c.execute(RELINK_SQL, {"id": track_id, "old": old, "new": new}).rowcount
            if n == 1:
                c.execute(RELINK_SCAN_STATE_SQL, {"old": old, "new": new})
        return n
    finally:
        c.close()


def test_r4a_relink_keeps_cues_playlists_and_history(tmp_path):
    music = tmp_path / "Music"
    old = _wav(music / "Old Folder" / "a.wav")
    db = tmp_path / "lib.db"
    s = LibraryStore(db, wal=True)
    src.record_folder(s, music)
    scan_folder(s, music, None)
    (t,) = s.all_tracks()
    s.set_cue_points(t.id, [CuePointRecord(index=1, position_sec=0.2, color="#ff6a1a", name="x")])
    s.set_loops(t.id, [LoopRecord(start_sec=0.1, end_sec=0.3)])
    s.set_beatgrid(t.id, BeatGridRecord(bpm=120.0, first_beat_sec=0.0))
    pid = s.create_playlist("set")
    s.set_playlist_tracks(pid, [t.id])
    s.record_play(t.id)
    s.close()

    new = music / "New Folder" / "a.wav"
    new.parent.mkdir()
    os.replace(old, new)
    assert _relink(db, t.id, str(old), str(new)) == 1

    s = LibraryStore(db, wal=True)
    (moved,) = s.all_tracks()
    assert (moved.id, moved.rel_path) == (t.id, str(new))
    assert [c.name for c in s.get_cue_points(t.id)] == ["x"]
    assert len(s.get_loops(t.id)) == 1 and s.get_beatgrid(t.id).bpm == 120.0
    assert s.get_playlist(pid).track_ids == [t.id]
    assert [tid for tid, _ in s.get_history()] == [t.id]
    assert str(new) in s.get_scan_mtimes() and str(old) not in s.get_scan_mtimes()
    scan_folder(s, music, None)                       # the next Rescan: no second row
    assert [x.id for x in s.all_tracks()] == [t.id]
    # folder membership follows the path (no source_tracks row is involved)
    (source,) = src.list_sources(s)
    assert source.track_count == 1
    s.close()


def test_r4a_relink_refuses_a_taken_path_or_a_stale_old_path(tmp_path):
    db = tmp_path / "lib.db"
    s = LibraryStore(db)
    a = s.upsert_track(Track(id=None, rel_path="/m/a.wav", title="a"))
    b = s.upsert_track(Track(id=None, rel_path="/m/b.wav", title="b"))
    s.close()
    assert _relink(db, a, "/m/a.wav", "/m/b.wav") == 0          # new path already a track
    assert _relink(db, a, "/m/wrong.wav", "/m/c.wav") == 0      # old path does not match the id
    assert _relink(db, b, "/m/a.wav", "/m/c.wav") == 0          # id / path mismatch
    s = LibraryStore(db)
    assert {t.rel_path for t in s.all_tracks()} == {"/m/a.wav", "/m/b.wav"}
    s.close()
