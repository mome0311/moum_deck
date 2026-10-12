"""SQLite-backed library store (F-07, F-08, F-09, F-10, F-14, F-15, F-16).

One `LibraryStore` = one SQLite file with this schema. A PC gets exactly one store
(location decided by `paths.py`); each USB drive gets its own store living on the drive
itself (`<usb_root>/.moum_deck/library.db`) so cue points/loops/grids/playlists travel
with the drive to another PC or OS (F-16) - the file format (SQLite) is the same on
Windows and macOS, no OS-specific encoding.

Track identity within a store is `rel_path` (relative to the store's root), so a USB
store never contains an absolute, machine-specific path.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .models import BeatGridRecord, CuePointRecord, LoopRecord, PlaylistInfo, Track

from dataclasses import fields as _dc_fields      # noqa: E402

_TRACK_COLUMNS = frozenset(f.name for f in _dc_fields(Track)) - {"id"}

logger = logging.getLogger(__name__)

# PRAGMA user_version this build writes. Databases created before it was recorded read 0 (and
# are migrated in place by the additive ALTER TABLEs below); a database with a HIGHER number was
# written by a newer moum deck - it is opened anyway (the tables only ever grew), but flagged
# (LibraryStore.newer_schema) so the UI can say so.
SCHEMA_VERSION = 1


class LibraryOpenError(Exception):
    """The database file could not be opened (corrupt / locked / read-only / not a database)."""


SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_path TEXT UNIQUE NOT NULL,
    title TEXT DEFAULT '',
    artist TEXT DEFAULT '',
    album TEXT DEFAULT '',
    genre TEXT DEFAULT '',
    year INTEGER,
    duration_sec REAL DEFAULT 0,
    bpm REAL,
    musical_key TEXT DEFAULT '',
    rating INTEGER DEFAULT 0,
    comment TEXT DEFAULT '',
    added_at TEXT NOT NULL,
    file_format TEXT DEFAULT '',
    bitrate INTEGER,
    has_artwork INTEGER DEFAULT 0,
    track_number INTEGER,
    disc_number INTEGER
);

CREATE TABLE IF NOT EXISTS cue_points (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    position_sec REAL NOT NULL,
    color TEXT DEFAULT '#3B82F6',
    name TEXT DEFAULT '',
    UNIQUE(track_id, idx)
);

CREATE TABLE IF NOT EXISTS loops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    start_sec REAL NOT NULL,
    end_sec REAL NOT NULL,
    name TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS beatgrid (
    track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    bpm REAL NOT NULL,
    first_beat_sec REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS waveform_cache (
    track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    bucket_size INTEGER NOT NULL,
    samplerate INTEGER NOT NULL,
    peaks BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS playlists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS playlist_tracks (
    playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    PRIMARY KEY (playlist_id, track_id)
);

CREATE TABLE IF NOT EXISTS play_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    played_at TEXT NOT NULL
);

-- Lets scan_folder() skip re-reading tags (2 mutagen.File() calls per file - one for
-- tags, one for artwork detection) for files whose mtime hasn't changed since the
-- last scan. A separate table (not a column on `tracks`) so this is purely additive
-- for an existing database file - no ALTER TABLE migration needed.
CREATE TABLE IF NOT EXISTS scan_state (
    rel_path TEXT PRIMARY KEY,
    mtime REAL NOT NULL
);

-- small key/value table (currently: "tag_schema", the scanner's tag-reading version, so an
-- improved tag reader can force one background re-read of already-scanned files)
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- where the library's tracks come from (Preferences > Library): a scanned folder or an
-- iTunes/Music XML import. Folder membership is by path prefix; an import lists its tracks
-- in source_tracks. Removing a source deletes the tracks no other source still covers.
CREATE TABLE IF NOT EXISTS library_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    last_scanned TEXT DEFAULT '',
    UNIQUE(kind, path)
);

CREATE TABLE IF NOT EXISTS source_tracks (
    source_id INTEGER NOT NULL REFERENCES library_sources(id) ON DELETE CASCADE,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    PRIMARY KEY (source_id, track_id)
);
"""

# Additive indexes (CREATE IF NOT EXISTS: an existing database gets them on its next open).
# Sorting / search columns of `tracks`, and the foreign-key columns that deleting a track or a
# playlist has to look up (without them every cascade scans the whole child table).
INDEXES = """
CREATE INDEX IF NOT EXISTS idx_tracks_title ON tracks(title);
CREATE INDEX IF NOT EXISTS idx_tracks_artist ON tracks(artist);
CREATE INDEX IF NOT EXISTS idx_tracks_album ON tracks(album);
CREATE INDEX IF NOT EXISTS idx_tracks_added_at ON tracks(added_at);
CREATE INDEX IF NOT EXISTS idx_playlist_tracks_order ON playlist_tracks(playlist_id, position);
CREATE INDEX IF NOT EXISTS idx_playlist_tracks_track ON playlist_tracks(track_id);
CREATE INDEX IF NOT EXISTS idx_history_played ON play_history(played_at);
CREATE INDEX IF NOT EXISTS idx_history_track ON play_history(track_id);
CREATE INDEX IF NOT EXISTS idx_loops_track ON loops(track_id);
CREATE INDEX IF NOT EXISTS idx_source_tracks_track ON source_tracks(track_id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_corruption(exc: sqlite3.Error) -> bool:
    """A damaged / non-database file (as opposed to a locked or read-only one)."""
    msg = str(exc).lower()
    if "malformed" in msg or "not a database" in msg or "corrupt" in msg:
        return True
    return isinstance(exc, sqlite3.DatabaseError) and not isinstance(exc, sqlite3.OperationalError)


def quarantine_db_files(db_path: Path) -> Path:
    """Move a damaged database (and its -wal / -shm / -journal side files) aside as
    `<name>.corrupt-<time>` so a fresh one can be created without losing the evidence."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = db_path.with_name(f"{db_path.name}.corrupt-{stamp}")
    n = 1
    while target.exists():
        n += 1
        target = db_path.with_name(f"{db_path.name}.corrupt-{stamp}-{n}")
    db_path.replace(target)
    for suffix in ("-wal", "-shm", "-journal"):
        side = db_path.with_name(db_path.name + suffix)
        try:
            if side.exists():
                side.replace(target.with_name(target.name + suffix))
        except OSError:
            pass
    return target


def open_store(db_path: Path, allow_recreate: bool = True) -> tuple["LibraryStore", str]:
    """Open `db_path` without ever raising for a bad file: returns (store, problem) where
    `problem` is "" or a one-line description of what was worked around. A damaged database
    is moved aside and replaced by a fresh one (`allow_recreate`; a USB drive's file is left
    alone instead - raises LibraryOpenError); a locked / read-only / unreachable one falls back
    to an in-memory store for the session (local library only - USB raises LibraryOpenError)."""
    db_path = Path(db_path)
    try:
        return LibraryStore(db_path), ""
    except (sqlite3.Error, OSError) as exc:
        first = exc
    if isinstance(first, sqlite3.Error) and _is_corruption(first):
        if not allow_recreate:
            raise LibraryOpenError(f"database is damaged: {first}") from first
        try:
            moved = quarantine_db_files(db_path)
            return LibraryStore(db_path), f"damaged; kept as {moved.name} and started a new library ({first})"
        except (sqlite3.Error, OSError) as exc2:
            first = exc2
    if not allow_recreate:
        raise LibraryOpenError(f"cannot open database: {first}") from first
    logger.error("library database %s unusable (%s); using a temporary in-memory library", db_path.name, first)
    return LibraryStore(":memory:"), f"unreadable ({first}); changes will not be saved this session"


class LibraryStore:
    def __init__(self, db_path: Path | str):
        # ":memory:" = a throw-away store (used when the real file can't be opened at all)
        self.in_memory = str(db_path) == ":memory:"
        self.db_path = Path(str(db_path))
        if not self.in_memory:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(":memory:" if self.in_memory else str(self.db_path),
                                     check_same_thread=False, timeout=5.0)
        try:
            self._init_schema()
        except BaseException:
            self._conn.close()
            raise

    def _init_schema(self):
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        # a file that is not a database / is damaged fails on the first statement that reads it
        self._conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        self.newer_schema = self._conn.execute("PRAGMA user_version").fetchone()[0] > SCHEMA_VERSION
        self._conn.executescript(SCHEMA)
        # additive migration: which BPM-detection version produced each stored grid
        # (older grids are re-analysed on their next load - see analysis_pipeline).
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(beatgrid)")}
        if "analysis_version" not in cols:
            self._conn.execute("ALTER TABLE beatgrid ADD COLUMN analysis_version INTEGER DEFAULT 1")
        # additive migration: the grid as analysed, kept while the user's edited grid is in
        # bpm / first_beat_sec (NULL = the stored grid is the analysed one) - for GRID RESET
        for col in ("analysed_bpm", "analysed_first_beat_sec"):
            if col not in cols:
                self._conn.execute(f"ALTER TABLE beatgrid ADD COLUMN {col} REAL")
        # additive migration: track / disc number (album ordering)
        track_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(tracks)")}
        for col in ("track_number", "disc_number"):
            if col not in track_cols:
                self._conn.execute(f"ALTER TABLE tracks ADD COLUMN {col} INTEGER")
        if "file_added_at" not in track_cols:
            self._conn.execute("ALTER TABLE tracks ADD COLUMN file_added_at TEXT")
        self._conn.executescript(INDEXES)
        if not self.newer_schema and self._conn.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self._conn.commit()
        # check_same_thread=False only lifts sqlite3's own thread-affinity check; it does
        # not make one connection object safe for concurrent use. Track loading runs on
        # its own background thread per load (see ui/main_window.py _load_track_worker)
        # while the GUI thread can simultaneously call search()/scan - without this lock,
        # overlapping cursor operations on the shared connection can raise or corrupt
        # results (e.g. two decks loaded back to back before the first finishes).
        self._lock = threading.Lock()
        # In-memory copy of the `tracks` table for the UI (see all_tracks()). The Track objects
        # are shared with whoever asked, and patched in place by update_track_fields; the list
        # is rebuilt (or appended to) when rows are added / removed.
        self.closed = False
        self._tracks_cache: list[Track] | None = None
        self._tracks_by_id: dict[int, Track] = {}
        self.tracks_generation = 0     # +1 whenever the set of tracks changed (not for field patches)

    def close(self):
        self.closed = True
        self._conn.close()

    def tracks_generation_now(self) -> int:
        """tracks_generation, with the in-memory list loaded first (a cheap no-op once it is)."""
        if self._tracks_cache is None and not self.closed:
            self.all_tracks()
        return self.tracks_generation

    @contextmanager
    def _cursor(self):
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            finally:
                cur.close()

    def _query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        """Lock-guarded read. Every plain `self._conn.execute(...)` read used to bypass
        `_cursor()` (and therefore the lock) entirely - harmless in a single-threaded
        test, but a real race against the write paths once track loading moved onto
        its own background thread per load (see _cursor's docstring / DEC-20). Route
        all reads through here too so the lock actually covers the whole connection."""
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    # ---- tracks -----------------------------------------------------
    def upsert_track(self, track: Track) -> int:
        with self._cursor() as cur:
            cur.execute(
                """INSERT INTO tracks (rel_path, title, artist, album, genre, year,
                        duration_sec, bpm, musical_key, rating, comment, added_at,
                        file_format, bitrate, has_artwork, track_number, disc_number, file_added_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(rel_path) DO UPDATE SET
                        title=excluded.title, artist=excluded.artist, album=excluded.album,
                        genre=excluded.genre, year=excluded.year,
                        duration_sec=excluded.duration_sec,
                        bpm=COALESCE(excluded.bpm, tracks.bpm),
                        musical_key=COALESCE(NULLIF(excluded.musical_key, ''), tracks.musical_key),
                        file_format=excluded.file_format,
                        bitrate=excluded.bitrate, has_artwork=excluded.has_artwork,
                        track_number=excluded.track_number, disc_number=excluded.disc_number,
                        file_added_at=COALESCE(NULLIF(tracks.file_added_at, ''), excluded.file_added_at)
                   """,
                (track.rel_path, track.title, track.artist, track.album, track.genre,
                 track.year, track.duration_sec, track.bpm, track.musical_key,
                 track.rating, track.comment, track.added_at or _now(),
                 track.file_format, track.bitrate, int(track.has_artwork),
                 track.track_number, track.disc_number, track.file_added_at or None),
            )
            row = cur.execute("SELECT * FROM tracks WHERE rel_path = ?", (track.rel_path,)).fetchone()
            self._cache_upsert(row)
            return row["id"]

    def is_empty(self) -> bool:
        return not self._query("SELECT 1 FROM tracks LIMIT 1")

    def get_track(self, track_id: int) -> Track | None:
        rows = self._query("SELECT * FROM tracks WHERE id = ?", (track_id,))
        return self._row_to_track(rows[0]) if rows else None

    def get_track_by_path(self, rel_path: str) -> Track | None:
        rows = self._query("SELECT * FROM tracks WHERE rel_path = ?", (rel_path,))
        return self._row_to_track(rows[0]) if rows else None

    def delete_track(self, track_id: int):
        with self._cursor() as cur:
            cur.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
            self._cache_drop()

    def update_track_fields(self, track_id: int, **fields):
        if not fields:
            return
        unknown = [k for k in fields if k not in _TRACK_COLUMNS]
        if unknown:            # column names are part of the SQL text: never anything else
            raise ValueError(f"unknown track field(s): {', '.join(sorted(unknown))}")
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._cursor() as cur:
            cur.execute(f"UPDATE tracks SET {cols} WHERE id = ?", (*fields.values(), track_id))
            cached = self._tracks_by_id.get(track_id) if self._tracks_cache is not None else None
            if cached is not None:         # keep the shared Track objects in step with the row
                row = cur.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
                if row is not None:
                    self._patch_track(cached, row)

    def search(self, query: str = "", sort_by: str = "title", descending: bool = False) -> list[Track]:
        allowed_sort = {"title", "artist", "album", "genre", "bpm", "musical_key", "rating", "added_at", "duration_sec"}
        sort_col = sort_by if sort_by in allowed_sort else "title"
        order = "DESC" if descending else "ASC"
        if query:
            like = f"%{query}%"
            rows = self._query(
                f"""SELECT * FROM tracks WHERE title LIKE ? OR artist LIKE ? OR album LIKE ?
                    OR genre LIKE ? ORDER BY {sort_col} {order}""",
                (like, like, like, like),
            )
        else:
            rows = self._query(f"SELECT * FROM tracks ORDER BY {sort_col} {order}")
        return [self._row_to_track(r) for r in rows]

    # ---- in-memory track list (UI) -----------------------------------------------------
    def all_tracks(self) -> list[Track]:
        """Every track, from an in-memory copy kept in step with the database (loaded once,
        then patched / extended by the write methods). The returned list and its Track objects
        are shared: do not modify the list; edit tracks only through update_track_fields."""
        with self._lock:
            if self._tracks_cache is None:
                rows = self._conn.execute(
                    "SELECT id, rel_path, title, artist, album, genre, year, duration_sec, bpm, musical_key, "
                    "rating, comment, added_at, COALESCE(file_added_at, ''), file_format, bitrate, "
                    "has_artwork, track_number, disc_number FROM tracks ORDER BY id").fetchall()
                # positional (Track's field order) - several times faster than row["name"] lookups
                self._tracks_cache = [Track(*r[:16], bool(r[16]), r[17], r[18]) for r in rows]
                self._tracks_by_id = {t.id: t for t in self._tracks_cache}
                self.tracks_generation += 1
            return self._tracks_cache

    def invalidate_track_cache(self):
        """Forget the in-memory track list (after rows were written behind the store's back,
        e.g. a bulk SQL import); the next all_tracks() reloads it."""
        with self._lock:
            self._cache_drop()

    def _cache_drop(self):
        self._tracks_cache = None
        self._tracks_by_id = {}
        self.tracks_generation += 1

    def _cache_upsert(self, row: sqlite3.Row):
        """A track row was inserted / updated by upsert_track (lock held)."""
        if self._tracks_cache is None:
            return
        existing = self._tracks_by_id.get(row["id"])
        if existing is not None:
            self._patch_track(existing, row)
        else:
            track = self._row_to_track(row)
            self._tracks_cache.append(track)
            self._tracks_by_id[track.id] = track
            self.tracks_generation += 1

    def _patch_track(self, track: Track, row: sqlite3.Row):
        fresh = self._row_to_track(row)
        for name in fresh.__dataclass_fields__:
            value = getattr(fresh, name)
            if getattr(track, name) != value:
                setattr(track, name, value)

    def _row_to_track(self, row: sqlite3.Row) -> Track:
        return Track(
            id=row["id"], rel_path=row["rel_path"], title=row["title"], artist=row["artist"],
            album=row["album"], genre=row["genre"], year=row["year"], duration_sec=row["duration_sec"],
            bpm=row["bpm"], musical_key=row["musical_key"], rating=row["rating"], comment=row["comment"],
            added_at=row["added_at"], file_format=row["file_format"], bitrate=row["bitrate"],
            has_artwork=bool(row["has_artwork"]),
            track_number=row["track_number"], disc_number=row["disc_number"],
            file_added_at=row["file_added_at"] or "",
        )

    # ---- cue points (F-07) -----------------------------------------------------
    def set_cue_points(self, track_id: int, cues: list[CuePointRecord]):
        with self._cursor() as cur:
            cur.execute("DELETE FROM cue_points WHERE track_id = ?", (track_id,))
            cur.executemany(
                "INSERT INTO cue_points (track_id, idx, position_sec, color, name) VALUES (?,?,?,?,?)",
                [(track_id, c.index, c.position_sec, c.color, c.name) for c in cues],
            )

    def get_cue_points(self, track_id: int) -> list[CuePointRecord]:
        rows = self._query(
            "SELECT idx, position_sec, color, name FROM cue_points WHERE track_id = ? ORDER BY idx", (track_id,)
        )
        return [CuePointRecord(index=r["idx"], position_sec=r["position_sec"], color=r["color"], name=r["name"]) for r in rows]

    # ---- loops -----------------------------------------------------
    def set_loops(self, track_id: int, loops: list[LoopRecord]):
        with self._cursor() as cur:
            cur.execute("DELETE FROM loops WHERE track_id = ?", (track_id,))
            cur.executemany(
                "INSERT INTO loops (track_id, start_sec, end_sec, name) VALUES (?,?,?,?)",
                [(track_id, l.start_sec, l.end_sec, l.name) for l in loops],
            )

    def get_loops(self, track_id: int) -> list[LoopRecord]:
        rows = self._query(
            "SELECT start_sec, end_sec, name FROM loops WHERE track_id = ?", (track_id,)
        )
        return [LoopRecord(start_sec=r["start_sec"], end_sec=r["end_sec"], name=r["name"]) for r in rows]

    # ---- beat grid (F-09) -----------------------------------------------------
    def set_beatgrid(self, track_id: int, grid: BeatGridRecord):
        with self._cursor() as cur:
            cur.execute(
                """INSERT INTO beatgrid (track_id, bpm, first_beat_sec, analysis_version,
                                        analysed_bpm, analysed_first_beat_sec) VALUES (?,?,?,?,?,?)
                   ON CONFLICT(track_id) DO UPDATE SET bpm=excluded.bpm, first_beat_sec=excluded.first_beat_sec,
                   analysis_version=excluded.analysis_version, analysed_bpm=excluded.analysed_bpm,
                   analysed_first_beat_sec=excluded.analysed_first_beat_sec""",
                (track_id, grid.bpm, grid.first_beat_sec, grid.analysis_version,
                 grid.analysed_bpm, grid.analysed_first_beat_sec),
            )

    def get_beatgrid(self, track_id: int) -> BeatGridRecord | None:
        rows = self._query("SELECT bpm, first_beat_sec, analysis_version, analysed_bpm, analysed_first_beat_sec "
                           "FROM beatgrid WHERE track_id = ?", (track_id,))
        if not rows:
            return None
        return BeatGridRecord(bpm=rows[0]["bpm"], first_beat_sec=rows[0]["first_beat_sec"],
                              analysis_version=rows[0]["analysis_version"] or 1,
                              analysed_bpm=rows[0]["analysed_bpm"],
                              analysed_first_beat_sec=rows[0]["analysed_first_beat_sec"])

    # ---- waveform cache (F-10) -----------------------------------------------------
    def set_waveform(self, track_id: int, bucket_size: int, samplerate: int, peaks_bytes: bytes):
        with self._cursor() as cur:
            cur.execute(
                """INSERT INTO waveform_cache (track_id, bucket_size, samplerate, peaks) VALUES (?,?,?,?)
                   ON CONFLICT(track_id) DO UPDATE SET bucket_size=excluded.bucket_size,
                        samplerate=excluded.samplerate, peaks=excluded.peaks""",
                (track_id, bucket_size, samplerate, peaks_bytes),
            )

    def get_waveform(self, track_id: int) -> tuple[int, int, bytes] | None:
        rows = self._query(
            "SELECT bucket_size, samplerate, peaks FROM waveform_cache WHERE track_id = ?", (track_id,)
        )
        return (rows[0]["bucket_size"], rows[0]["samplerate"], rows[0]["peaks"]) if rows else None

    # ---- playlists (F-14) -----------------------------------------------------
    def create_playlist(self, name: str) -> int:
        with self._cursor() as cur:
            cur.execute("INSERT INTO playlists (name, created_at) VALUES (?, ?)", (name, _now()))
            return cur.lastrowid

    def delete_playlist(self, playlist_id: int):
        with self._cursor() as cur:
            cur.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))

    def rename_playlist(self, playlist_id: int, name: str):
        with self._cursor() as cur:
            cur.execute("UPDATE playlists SET name = ? WHERE id = ?", (name, playlist_id))

    def set_playlist_tracks(self, playlist_id: int, track_ids: list[int]):
        with self._cursor() as cur:
            cur.execute("DELETE FROM playlist_tracks WHERE playlist_id = ?", (playlist_id,))
            cur.executemany(
                "INSERT INTO playlist_tracks (playlist_id, track_id, position) VALUES (?,?,?)",
                [(playlist_id, tid, i) for i, tid in enumerate(track_ids)],
            )

    def get_playlist(self, playlist_id: int) -> PlaylistInfo | None:
        """One playlist (name + track ids in playlist order), or None if it does not exist."""
        rows = self._query("SELECT id, name, created_at FROM playlists WHERE id = ?", (playlist_id,))
        if not rows:
            return None
        track_rows = self._query(
            "SELECT track_id FROM playlist_tracks WHERE playlist_id = ? ORDER BY position", (playlist_id,))
        return PlaylistInfo(id=rows[0]["id"], name=rows[0]["name"], created_at=rows[0]["created_at"],
                            track_ids=[t["track_id"] for t in track_rows])

    def get_playlist_tracks(self, playlist_id: int) -> list[Track]:
        """The playlist's tracks (full `Track` rows: title/artist/album/bpm/musical_key/
        duration_sec ...) in playlist order. Empty list for an unknown playlist."""
        rows = self._query(
            """SELECT t.* FROM playlist_tracks pt JOIN tracks t ON t.id = pt.track_id
               WHERE pt.playlist_id = ? ORDER BY pt.position""", (playlist_id,))
        return [self._row_to_track(r) for r in rows]

    def list_playlists(self) -> list[PlaylistInfo]:
        rows = self._query("SELECT id, name, created_at FROM playlists ORDER BY name")
        members: dict[int, list[int]] = {}
        for r in self._query("SELECT playlist_id, track_id FROM playlist_tracks ORDER BY playlist_id, position"):
            members.setdefault(r["playlist_id"], []).append(r["track_id"])
        return [PlaylistInfo(id=r["id"], name=r["name"], created_at=r["created_at"],
                             track_ids=members.get(r["id"], [])) for r in rows]

    # ---- play history (F-15) -----------------------------------------------------
    def record_play(self, track_id: int):
        with self._cursor() as cur:
            cur.execute("INSERT INTO play_history (track_id, played_at) VALUES (?, ?)", (track_id, _now()))

    def get_history(self, limit: int = 200) -> list[tuple[int, str]]:
        rows = self._query(
            "SELECT track_id, played_at FROM play_history ORDER BY played_at DESC LIMIT ?", (limit,)
        )
        return [(r["track_id"], r["played_at"]) for r in rows]

    def beatgrid_states(self) -> dict[int, tuple[int, bool]]:
        """track id -> (analysis_version, hand_edited) of its stored beat grid; tracks
        without a grid are absent. One query instead of a get_beatgrid() per track."""
        return {r["track_id"]: (r["analysis_version"] or 1, r["analysed_bpm"] is not None)
                for r in self._query("SELECT track_id, analysis_version, analysed_bpm FROM beatgrid")}

    # ---- meta (key/value) -----------------------------------------------------
    def get_meta(self, key: str, default: str = "") -> str:
        rows = self._query("SELECT value FROM meta WHERE key = ?", (key,))
        return rows[0]["value"] if rows else default

    def set_meta(self, key: str, value: str):
        with self._cursor() as cur:
            cur.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    # ---- library sources (library/sources.py) -----------------------------------------------------
    def upsert_source(self, kind: str, path: str) -> int:
        with self._cursor() as cur:
            cur.execute("INSERT OR IGNORE INTO library_sources (kind, path) VALUES (?, ?)", (kind, path))
            return cur.execute("SELECT id FROM library_sources WHERE kind = ? AND path = ?",
                               (kind, path)).fetchone()["id"]

    def mark_source_scanned(self, source_id: int):
        with self._cursor() as cur:
            cur.execute("UPDATE library_sources SET last_scanned = ? WHERE id = ?", (_now(), source_id))

    def list_source_rows(self) -> list[dict]:
        rows = self._query("SELECT id, kind, path, last_scanned FROM library_sources ORDER BY id")
        return [dict(r) for r in rows]

    def delete_source_row(self, source_id: int):
        with self._cursor() as cur:
            cur.execute("DELETE FROM library_sources WHERE id = ?", (source_id,))

    def add_source_tracks(self, source_id: int, track_ids: list[int]):
        if not track_ids:
            return
        with self._cursor() as cur:
            cur.executemany("INSERT OR IGNORE INTO source_tracks (source_id, track_id) VALUES (?, ?)",
                            [(source_id, tid) for tid in track_ids])

    def source_track_ids(self, source_id: int) -> set[int]:
        return {r["track_id"] for r in self._query(
            "SELECT track_id FROM source_tracks WHERE source_id = ?", (source_id,))}

    def all_track_paths(self) -> list[tuple[int, str]]:
        return [(r["id"], r["rel_path"]) for r in self._query("SELECT id, rel_path FROM tracks")]

    def track_added_times(self) -> dict[int, str]:
        return {r["id"]: r["added_at"] for r in self._query("SELECT id, added_at FROM tracks")}

    def track_count(self) -> int:
        return self._query("SELECT COUNT(*) AS n FROM tracks")[0]["n"]

    def track_ids_in_playlists(self, track_ids) -> set[int]:
        wanted = set(track_ids)
        if not wanted:
            return set()
        return {r["track_id"] for r in self._query("SELECT DISTINCT track_id FROM playlist_tracks")} & wanted

    def delete_tracks(self, track_ids: list[int]) -> int:
        """Delete tracks and, through the foreign keys, their cue points, loops, beat grid,
        waveform cache, playlist entries, play history and source membership; the scan
        cache rows go too, so adding the folder again re-reads the files. Audio files on
        disk are never touched."""
        ids = list(track_ids)
        removed = 0
        with self._cursor() as cur:
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                marks = ",".join("?" * len(chunk))
                paths = [r["rel_path"] for r in cur.execute(
                    f"SELECT rel_path FROM tracks WHERE id IN ({marks})", chunk)]
                cur.executemany("DELETE FROM scan_state WHERE rel_path = ?", [(p,) for p in paths])
                cur.execute(f"DELETE FROM tracks WHERE id IN ({marks})", chunk)
                removed += cur.rowcount
            self._cache_drop()
        return removed

    # ---- scan cache (scanner.py incremental rescan) -----------------------------------------------------
    def get_scan_mtimes(self) -> dict[str, float]:
        rows = self._query("SELECT rel_path, mtime FROM scan_state")
        return {r["rel_path"]: r["mtime"] for r in rows}

    def set_scan_mtime(self, rel_path: str, mtime: float):
        with self._cursor() as cur:
            cur.execute(
                "INSERT INTO scan_state (rel_path, mtime) VALUES (?, ?) "
                "ON CONFLICT(rel_path) DO UPDATE SET mtime=excluded.mtime",
                (rel_path, mtime),
            )
