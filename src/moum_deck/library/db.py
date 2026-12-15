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
import ntpath
import os
import sqlite3
import sys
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

# How long a statement waits for another connection's lock before "database is locked".
# The same 5 s the connection always had (sqlite3.connect(timeout=5.0)); named so the
# data_version poll can restore it after its own no-wait read.
BUSY_TIMEOUT_MS = 5000
# a folder scan's batch write (write_scanned) waits for a file locked by another app in short
# attempts, releasing the connection lock in between so the window's reads are not held up
SCAN_WRITE_WAIT_MS = 100
SCAN_WRITE_PAUSE_SEC = 0.05
SCAN_WRITE_GIVE_UP_SEC = 60.0
# wal_checkpoint(TRUNCATE) on close waits at most this long for another process's readers
# (moum player) - quitting must not hang; an unfinished checkpoint loses nothing (the -wal
# file keeps the changes and the next connection to close checkpoints them).
CLOSE_CHECKPOINT_TIMEOUT_MS = 1000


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

# tracks columns added for moum player interop (R3), in this order, after file_added_at
RELEASE_COLUMNS = ("album_artist", "label", "catalog_no")

# moum player (R2) writes a row here after it rewrote a file's tags (INSERT OR REPLACE, one short
# transaction); moum deck re-reads the tag columns of exactly those files when it notices the
# external commit, then deletes the rows it handled. rel_path is spelt as in tracks.rel_path.
RESCAN_REQUESTS_SQL = """CREATE TABLE IF NOT EXISTS rescan_requests (
    rel_path TEXT PRIMARY KEY,
    requested_at TEXT NOT NULL,
    source TEXT DEFAULT 'player'
)"""

# moum player (D-4) adds a row here for a change it wants moum deck to make while moum deck
# may be running (a rating, a play, one of its playlists); moum deck applies the rows in id
# order with its own write paths and deletes them (library/player_changes.py).
PLAYER_CHANGES_SQL = """CREATE TABLE IF NOT EXISTS player_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    rel_path TEXT,
    value TEXT,
    requested_at TEXT NOT NULL,
    source TEXT DEFAULT 'player'
)"""

# What this moum deck understands, for another app to check before it uses a feature:
# ('player_changes', 1) = moum deck applies player_changes rows. Rewritten on every open.
DECK_CAPABILITIES_SQL = """CREATE TABLE IF NOT EXISTS deck_capabilities (
    name TEXT PRIMARY KEY,
    version INTEGER NOT NULL
)"""
DECK_CAPABILITIES = (("player_changes", 1),)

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


# rel_path from another app: on Windows the same file can be spelt with / or \ and any case
FOLD_PATHS = os.name == "nt"


def fold_path(rel_path: str) -> str:
    """os.path.normcase as on Windows (the comparison find_track_for_rel_path falls back to)."""
    return ntpath.normcase(rel_path or "")


def track_id_for_rel_path(conn, rel_path: str) -> int | None:
    """tracks.id for `rel_path` as find_track_for_rel_path matches it, read through `conn`
    (a connection or a cursor already holding the store's lock)."""
    if not rel_path:
        return None
    row = conn.execute("SELECT id FROM tracks WHERE rel_path = ?", (rel_path,)).fetchone()
    if row is None and FOLD_PATHS:
        row = conn.execute("SELECT id FROM tracks WHERE moum_fold_path(rel_path) = ? ORDER BY id LIMIT 1",
                           (fold_path(rel_path),)).fetchone()
    return row[0] if row is not None else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_locked(exc: BaseException) -> bool:
    """Another connection (moum player writing) held the file past the busy timeout: the file
    is fine, only not available right now."""
    msg = str(exc).lower()
    return isinstance(exc, sqlite3.OperationalError) and ("locked" in msg or "busy" in msg)


def _is_corruption(exc: sqlite3.Error) -> bool:
    """A damaged / non-database file (as opposed to a locked or read-only one)."""
    msg = str(exc).lower()
    if "malformed" in msg or "not a database" in msg or "corrupt" in msg:
        return True
    return isinstance(exc, sqlite3.DatabaseError) and not isinstance(exc, sqlite3.OperationalError)


# Windows refuses to rename a file another process has open (moum player reading the same
# local library): ERROR_SHARING_VIOLATION / ERROR_LOCK_VIOLATION. quarantine_db_files retries
# that for a few seconds - the other program may close it - before giving up.
QUARANTINE_RETRY_SEC = 5.0
QUARANTINE_RETRY_INTERVAL_SEC = 0.2
_SHARING_VIOLATION_WINERRORS = (32, 33)


class DatabaseInUseError(OSError):
    """A damaged database could not be moved aside because another program (moum player, ...)
    keeps it open."""


def _is_sharing_violation(exc: OSError) -> bool:
    return getattr(exc, "winerror", None) in _SHARING_VIOLATION_WINERRORS


def _replace_retrying(src: Path, dst: Path, deadline: float):
    """src.replace(dst), retried while Windows reports the file as open elsewhere."""
    while True:
        try:
            src.replace(dst)
            return
        except OSError as exc:
            if not _is_sharing_violation(exc) or time.monotonic() >= deadline:
                raise
        time.sleep(QUARANTINE_RETRY_INTERVAL_SEC)


def quarantine_db_files(db_path: Path) -> Path:
    """Move a damaged database (and its -wal / -shm / -journal side files) aside as
    `<name>.corrupt-<time>` so a fresh one can be created without losing the evidence.
    While another process holds the file open (Windows: sharing violation) the move is
    retried for up to QUARANTINE_RETRY_SEC; still held -> DatabaseInUseError."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = db_path.with_name(f"{db_path.name}.corrupt-{stamp}")
    n = 1
    while target.exists():
        n += 1
        target = db_path.with_name(f"{db_path.name}.corrupt-{stamp}-{n}")
    deadline = time.monotonic() + QUARANTINE_RETRY_SEC
    try:
        _replace_retrying(db_path, target, deadline)
    except OSError as exc:
        if _is_sharing_violation(exc):
            raise DatabaseInUseError(exc.errno, f"{db_path.name} is open in another program ({exc})") from exc
        raise
    for suffix in ("-wal", "-shm", "-journal"):
        side = db_path.with_name(db_path.name + suffix)
        try:
            if side.exists():
                _replace_retrying(side, target.with_name(target.name + suffix), deadline)
        except OSError:
            pass
    return target


def is_network_path(path: Path | str) -> bool:
    """True for a database on a network share (UNC path, or a mapped network drive on
    Windows). WAL needs shared memory between the processes using the file, which a network
    file system does not provide - such a database keeps the rollback journal. Other OSes:
    only the UNC form is recognised (a mounted share looks like a local path)."""
    s = str(path)
    if s.startswith(("\\\\", "//")):
        return True
    if sys.platform == "win32":
        try:
            import ctypes
            drive = os.path.splitdrive(os.path.abspath(s))[0]
            if drive.startswith(("\\\\", "//")):
                return True
            if drive:
                return ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == 4    # DRIVE_REMOTE
        except Exception:  # noqa: BLE001 - unknown: treat as local (the old behaviour is the fallback anyway)
            return False
    return False


def open_store(db_path: Path, allow_recreate: bool = True, wal: bool = False) -> tuple["LibraryStore", str]:
    """Open `db_path` without ever raising for a bad file: returns (store, problem) where
    `problem` is "" or a one-line description of what was worked around. A damaged database
    is moved aside and replaced by a fresh one (`allow_recreate`; a USB drive's file is left
    alone instead - raises LibraryOpenError); a locked / read-only / unreachable one falls back
    to an in-memory store for the session (local library only - USB raises LibraryOpenError).
    `wal`: switch the file to WAL journaling (the local library only - see LibraryStore)."""
    db_path = Path(db_path)
    try:
        return LibraryStore(db_path, wal=wal), ""
    except (sqlite3.Error, OSError) as exc:
        first = exc
    in_use = False
    if isinstance(first, sqlite3.Error) and _is_corruption(first):
        if not allow_recreate:
            raise LibraryOpenError(f"database is damaged: {first}") from first
        try:
            moved = quarantine_db_files(db_path)
            return LibraryStore(db_path, wal=wal), f"damaged; kept as {moved.name} and started a new library ({first})"
        except DatabaseInUseError as exc2:
            first, in_use = exc2, True
        except (sqlite3.Error, OSError) as exc2:
            first = exc2
    if not allow_recreate:
        raise LibraryOpenError(f"cannot open database: {first}") from first
    logger.error("library database %s unusable (%s); using a temporary in-memory library", db_path.name, first)
    store = LibraryStore(":memory:")
    if _is_locked(first):
        # only busy, not broken: LibraryManager.reopen_local_if_free() switches to the real file
        # as soon as the other app lets go (while nothing was changed in the stand-in)
        store.locked_fallback = True
        return store, f"in use by another app ({first}); opened as soon as it is free"
    if in_use:
        # what the user is told (ui: "local_in_use"): another app such as moum player has it open
        store.damaged_in_use = True
        return store, (f"damaged, and it could not be moved aside because another app (such as moum player) "
                       f"has it open ({first}); changes will not be saved this session")
    return store, f"unreadable ({first}); changes will not be saved this session"


class WriteCancelled(Exception):
    """write_scanned gave up because the caller cancelled while the file was locked."""


class LibraryStore:
    def __init__(self, db_path: Path | str, wal: bool = False, open_timeout_ms: int | None = None):
        """`wal`: put the file in WAL journal mode (readers and one writer no longer block
        each other - moum player reads the same local library). Only for the local library
        on a local disk: a USB drive's store (FAT/exFAT, carried to other machines) and a
        database on a network share keep the rollback journal. When WAL cannot be turned on
        (read-only file / medium, another process holding the file) the store simply keeps
        the mode the file has (`self.wal` tells which).
        `open_timeout_ms`: how long opening waits for a file locked by another process (default
        BUSY_TIMEOUT_MS) - a quick retry from the GUI thread gives up at once instead of
        freezing the window; once open, the store waits the usual BUSY_TIMEOUT_MS."""
        # ":memory:" = a throw-away store (used when the real file can't be opened at all)
        self.in_memory = str(db_path) == ":memory:"
        self.db_path = Path(str(db_path))
        self.wal = False
        self.damaged_in_use = False       # set by open_store: the fallback for a damaged file held open elsewhere
        self.locked_fallback = False      # set by open_store: the stand-in while the real file is locked
        self._data_version: int | None = None
        if not self.in_memory:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        wait_ms = BUSY_TIMEOUT_MS if open_timeout_ms is None else max(0, int(open_timeout_ms))
        self._conn = sqlite3.connect(":memory:" if self.in_memory else str(self.db_path),
                                     check_same_thread=False, timeout=wait_ms / 1000)
        self._conn.create_function("moum_fold_path", 1, fold_path, deterministic=True)
        try:
            self._init_schema()
            # after the schema step: a locked / damaged file has failed by now exactly as
            # before (no extra wait for the journal-mode switch on the way to the fallback)
            if wal and not self.in_memory:
                self._enable_wal()
            if wait_ms != BUSY_TIMEOUT_MS:
                self._conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        except BaseException:
            self._conn.close()
            raise
        if not self.in_memory:
            try:
                self._data_version = self._conn.execute("PRAGMA data_version").fetchone()[0]
            except sqlite3.Error:
                self._data_version = None
        self._changes_after_open = self._conn.total_changes

    def untouched(self) -> bool:
        """Nothing was written through this store since it was opened (the schema aside)."""
        return not self.closed and self._conn.total_changes == self._changes_after_open

    def _enable_wal(self):
        if is_network_path(self.db_path):
            logger.info("library database %s is on a network drive; keeping the rollback journal",
                        self.db_path.name)
            return
        try:
            mode = self._conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        except sqlite3.Error as exc:            # read-only medium, busy, ...: keep the old mode
            logger.warning("could not switch %s to WAL (%s); keeping its journal mode", self.db_path.name, exc)
            return
        self.wal = str(mode).lower() == "wal"
        if not self.wal:
            logger.warning("library database %s stays in %s journal mode", self.db_path.name, mode)

    def _has_column(self, table: str, column: str) -> bool:
        return column in {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}

    def _add_column(self, table: str, column: str, decl: str):
        """ALTER TABLE ... ADD COLUMN, tolerating a second moum deck (or anything else) that
        added the same column between our PRAGMA table_info and this ALTER: "duplicate column
        name" is the result we wanted, not a reason to give up on the file."""
        try:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        except sqlite3.OperationalError as exc:
            if "duplicate column" in str(exc).lower() and self._has_column(table, column):
                logger.info("%s.%s was added by another connection at the same time", table, column)
                return
            raise

    def _ensure_optional_column(self, table: str, column: str, decl: str) -> bool:
        """An additive column the code can live without: added when missing; True when it is
        there afterwards. A file that cannot be written (read-only medium / file) keeps working
        without it instead of being treated as unusable."""
        if self._has_column(table, column):
            return True
        try:
            self._add_column(table, column, decl)
            return True
        except sqlite3.OperationalError as exc:
            if "readonly" in str(exc).lower() or "read-only" in str(exc).lower():
                logger.warning("cannot add %s.%s to %s (%s); working without it", table, column,
                               self.db_path.name, exc)
                return False
            raise

    def _ensure_optional_table(self, table: str, create_sql: str) -> bool:
        """An additive table the code can live without (see _ensure_optional_column): created
        when missing; False when a read-only file cannot get it."""
        if self._conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                              (table,)).fetchone():
            return True
        try:
            self._conn.execute(create_sql)
            return True
        except sqlite3.OperationalError as exc:
            if "readonly" in str(exc).lower() or "read-only" in str(exc).lower():
                logger.warning("cannot create %s in %s (%s); working without it", table, self.db_path.name, exc)
                return False
            raise

    def _ensure_optional_statement(self, sql: str) -> bool:
        """An additive index / statement the code can live without: False when a read-only
        file cannot take it (see _ensure_optional_column)."""
        try:
            self._conn.execute(sql)
            return True
        except sqlite3.OperationalError as exc:
            if "readonly" in str(exc).lower() or "read-only" in str(exc).lower():
                logger.warning("cannot change %s (%s); working without it", self.db_path.name, exc)
                return False
            raise

    def _write_capabilities(self):
        """deck_capabilities: what this moum deck understands (moum player checks it before it
        writes player_changes). A read-only file opens without it."""
        if not self._ensure_optional_table("deck_capabilities", DECK_CAPABILITIES_SQL):
            return
        for name, version in DECK_CAPABILITIES:
            self._ensure_optional_statement(
                f"INSERT OR REPLACE INTO deck_capabilities (name, version) VALUES ('{name}', {int(version)})")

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
            self._add_column("beatgrid", "analysis_version", "INTEGER DEFAULT 1")
        # additive migration: the grid as analysed, kept while the user's edited grid is in
        # bpm / first_beat_sec (NULL = the stored grid is the analysed one) - for GRID RESET
        for col in ("analysed_bpm", "analysed_first_beat_sec"):
            if col not in cols:
                self._add_column("beatgrid", col, "REAL")
        # additive migration: track / disc number (album ordering)
        track_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(tracks)")}
        for col in ("track_number", "disc_number"):
            if col not in track_cols:
                self._add_column("tracks", col, "INTEGER")
        if "file_added_at" not in track_cols:
            self._add_column("tracks", "file_added_at", "TEXT")
        # additive migration (moum player interop, D4/D5): who recorded a play ('deck' = loaded
        # onto a deck here, 'player' = played in moum player) and when a playlist last changed.
        # Appended at the end of the tables, NULL-able / with a DEFAULT, so an older moum deck's
        # INSERTs (which do not name them) keep working. Only moum deck migrates; a file that
        # cannot be altered (read-only medium) opens without them (the flags below say so).
        self.has_history_source = self._ensure_optional_column("play_history", "source", "TEXT DEFAULT 'deck'")
        self.has_playlist_updated_at = self._ensure_optional_column("playlists", "updated_at", "TEXT")
        # additive (moum player interop, R3): release tags. Appended at the end of `tracks` with
        # a DEFAULT, so an older moum deck's INSERTs (which do not name them) keep working.
        self.has_release_columns = all(
            [self._ensure_optional_column("tracks", col, "TEXT DEFAULT ''") for col in RELEASE_COLUMNS])
        # additive (moum player interop, R2): files whose tags another app rewrote; moum deck
        # re-reads just those (scanner.apply_rescan_requests) and deletes the rows
        self.has_rescan_requests = self._ensure_optional_table("rescan_requests", RESCAN_REQUESTS_SQL)
        # additive (moum player interop, D-4): changes moum player hands over while moum deck runs,
        # and which of moum player's playlists a row is (origin / origin_key; one row per key)
        self.has_player_changes = self._ensure_optional_table("player_changes", PLAYER_CHANGES_SQL)
        self.has_playlist_origin = all([
            self._ensure_optional_column("playlists", "origin", "TEXT DEFAULT 'deck'"),
            self._ensure_optional_column("playlists", "origin_key", "TEXT")])
        if self.has_playlist_origin:
            self._ensure_optional_statement(
                "CREATE UNIQUE INDEX IF NOT EXISTS playlists_player_key ON playlists(origin_key) "
                "WHERE origin = 'player'")
        self._conn.executescript(INDEXES)
        # D-4: a player play is looked up by (track, time) before it is added (no doubles)
        self._ensure_optional_statement(
            "CREATE INDEX IF NOT EXISTS idx_history_track_played ON play_history(track_id, played_at)")
        self._write_capabilities()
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
        # threads inside a write of the shared connection (waiting for _lock, or for SQLite's
        # write lock): a background writer on a side connection (player_changes) lets go of the
        # write lock between its batches only while this is above 0
        self._writers = 0
        self._writers_lock = threading.Lock()
        # In-memory copy of the `tracks` table for the UI (see all_tracks()). The Track objects
        # are shared with whoever asked, and patched in place by update_track_fields; the list
        # is rebuilt (or appended to) when rows are added / removed.
        self.closed = False
        self._tracks_cache: list[Track] | None = None
        self._tracks_by_id: dict[int, Track] = {}
        self.tracks_generation = 0     # +1 whenever the set of tracks changed (not for field patches)

    def close(self):
        if not self.closed and self.wal:
            self._checkpoint_on_close()
        self.closed = True
        self._conn.close()

    def _checkpoint_on_close(self):
        """Fold the -wal file back into the database and empty it, so a copy of the folder
        taken after moum deck quits is complete. Bounded: waits at most ~2 s for a background
        thread of ours and CLOSE_CHECKPOINT_TIMEOUT_MS for another process's readers."""
        if not self._lock.acquire(timeout=2.0):
            logger.warning("library busy at close; skipping the WAL checkpoint")
            return
        try:
            self._conn.execute(f"PRAGMA busy_timeout = {CLOSE_CHECKPOINT_TIMEOUT_MS}")
            busy, _log, _done = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if busy:
                logger.info("WAL checkpoint at close was blocked by another reader; "
                            "the changes stay in %s-wal until the next checkpoint", self.db_path.name)
        except sqlite3.Error as exc:
            logger.warning("WAL checkpoint at close failed: %s", exc)
        finally:
            self._lock.release()

    def poll_external_change(self) -> bool:
        """True when another connection (another process: moum player, a script) committed to
        this database since the previous call. Our own writes never count (SQLite's
        PRAGMA data_version only moves for other connections' commits). Never blocks: if a
        background thread of ours is using the connection, or the file is locked right now,
        it answers False and the next call sees the change instead. The caller decides what
        to reload (invalidate_track_cache() and the views)."""
        if self.in_memory or self.closed:
            return False
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self.closed:
                return False
            try:
                self._conn.execute("PRAGMA busy_timeout = 0")
                version = self._conn.execute("PRAGMA data_version").fetchone()[0]
            except sqlite3.Error:
                return False
            finally:
                try:
                    self._conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
                except sqlite3.Error:
                    pass
        finally:
            self._lock.release()
        changed = self._data_version is not None and version != self._data_version
        self._data_version = version
        return changed

    def tracks_generation_now(self) -> int:
        """tracks_generation, with the in-memory list loaded first (a cheap no-op once it is)."""
        if self._tracks_cache is None and not self.closed:
            self.all_tracks()
        return self.tracks_generation

    @property
    def writers_waiting(self) -> int:
        return self._writers

    @contextmanager
    def _writing(self):
        with self._writers_lock:
            self._writers += 1
        try:
            yield
        finally:
            with self._writers_lock:
                self._writers -= 1

    @contextmanager
    def _cursor(self):
        with self._writing(), self._lock:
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
    def upsert_track(self, track: Track, release_tags: bool = True) -> int:
        """`release_tags=False`: a source that does not know album_artist / label / catalog_no
        (iTunes) - the columns get their default on INSERT but an existing row keeps its values."""
        with self._cursor() as cur:
            cur.execute(*self._upsert_statement(track, release_tags))
            row = cur.execute("SELECT * FROM tracks WHERE rel_path = ?", (track.rel_path,)).fetchone()
            self._cache_upsert(row)
            return row["id"]

    def _upsert_statement(self, track: Track, release_tags: bool = True) -> tuple[str, tuple]:
        """The INSERT ... ON CONFLICT statement and its values for one track (upsert_track)."""
        release = self.has_release_columns
        extra_cols = "".join(f", {c}" for c in RELEASE_COLUMNS) if release else ""
        extra_set = ("".join(f", {c}=excluded.{c}" for c in RELEASE_COLUMNS)
                     if release and release_tags else "")
        extra_vals = tuple(getattr(track, c) or "" for c in RELEASE_COLUMNS) if release else ()
        sql = f"""INSERT INTO tracks (rel_path, title, artist, album, genre, year,
                    duration_sec, bpm, musical_key, rating, comment, added_at,
                    file_format, bitrate, has_artwork, track_number, disc_number, file_added_at{extra_cols})
               VALUES ({",".join("?" * (18 + len(extra_vals)))})
               ON CONFLICT(rel_path) DO UPDATE SET
                    title=excluded.title, artist=excluded.artist, album=excluded.album,
                    genre=excluded.genre, year=excluded.year,
                    duration_sec=excluded.duration_sec,
                    bpm=COALESCE(excluded.bpm, tracks.bpm),
                    musical_key=COALESCE(NULLIF(excluded.musical_key, ''), tracks.musical_key),
                    file_format=excluded.file_format,
                    bitrate=excluded.bitrate, has_artwork=excluded.has_artwork,
                    track_number=excluded.track_number, disc_number=excluded.disc_number,
                    file_added_at=COALESCE(NULLIF(tracks.file_added_at, ''), excluded.file_added_at){extra_set}
               """
        params = (track.rel_path, track.title, track.artist, track.album, track.genre,
                  track.year, track.duration_sec, track.bpm, track.musical_key,
                  track.rating, track.comment, track.added_at or _now(),
                  track.file_format, track.bitrate, int(track.has_artwork),
                  track.track_number, track.disc_number, track.file_added_at or None) + extra_vals
        return sql, params

    def write_scanned(self, items: list[tuple[Track, float]],
                      should_cancel=None) -> list[int]:
        """The tracks a folder scan read, with each file's mtime: written in ONE transaction
        (one commit for the whole batch instead of two per file). Row ids in `items` order.

        A file locked by another app (moum player writing) is waited for in short attempts
        with the connection lock released in between, so the window's reads of this store are
        never held up behind the scan's wait (they would freeze for the whole busy timeout).
        Raises after SCAN_WRITE_GIVE_UP_SEC, or at once for any other error (nothing written).
        `should_cancel()` is asked between attempts (the first attempt is always made): True
        raises WriteCancelled, nothing written - a Cancel during a long lock takes effect at once."""
        if not items:
            return []
        deadline = time.monotonic() + SCAN_WRITE_GIVE_UP_SEC
        while True:
            with self._writing(), self._lock:      # counted as a writer while it holds / waits for the lock
                rows = None
                try:
                    self._conn.execute(f"PRAGMA busy_timeout = {SCAN_WRITE_WAIT_MS}")
                    cur = self._conn.cursor()
                    try:
                        rows = []
                        for track, mtime in items:
                            cur.execute(*self._upsert_statement(track))
                            cur.execute(
                                "INSERT INTO scan_state (rel_path, mtime) VALUES (?, ?) "
                                "ON CONFLICT(rel_path) DO UPDATE SET mtime=excluded.mtime",
                                (track.rel_path, mtime))
                            rows.append(cur.execute("SELECT * FROM tracks WHERE rel_path = ?",
                                                    (track.rel_path,)).fetchone())
                        self._conn.commit()
                    except BaseException:
                        rows = None
                        self._conn.rollback()
                        raise
                    finally:
                        cur.close()
                except sqlite3.OperationalError as exc:
                    if not _is_locked(exc) or time.monotonic() >= deadline:
                        raise
                finally:
                    try:
                        self._conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
                    except sqlite3.Error:
                        pass
                if rows is not None:
                    for row in rows:          # the cached list only after the commit held
                        self._cache_upsert(row)
                    return [row["id"] for row in rows]
            if should_cancel is not None and should_cancel():
                raise WriteCancelled("cancelled while the library file was locked")
            time.sleep(SCAN_WRITE_PAUSE_SEC)   # lock released: the window can read meanwhile

    def is_empty(self) -> bool:
        return not self._query("SELECT 1 FROM tracks LIMIT 1")

    def get_track(self, track_id: int) -> Track | None:
        rows = self._query("SELECT * FROM tracks WHERE id = ?", (track_id,))
        return self._row_to_track(rows[0]) if rows else None

    def get_track_by_path(self, rel_path: str) -> Track | None:
        rows = self._query("SELECT * FROM tracks WHERE rel_path = ?", (rel_path,))
        return self._row_to_track(rows[0]) if rows else None

    @contextmanager
    def immediate_transaction(self):
        """One write transaction taken up front (BEGIN IMMEDIATE): another process cannot slip
        a write in between our read and our write. Yields the cursor; commits at the end,
        rolls back on an exception. Holds the connection lock throughout."""
        with self._writing(), self._lock:
            if self._conn.in_transaction:
                self._conn.commit()
            cur = self._conn.cursor()
            try:
                cur.execute("BEGIN IMMEDIATE")
                yield cur
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
            finally:
                cur.close()

    def open_side_connection(self) -> sqlite3.Connection:
        """A second connection to the same file for work done off the window's thread
        (player_changes): set up like the shared one, used without the store's lock. Close it
        when done. WAL lets the shared connection keep reading while it writes."""
        if self.in_memory or self.closed:
            raise sqlite3.OperationalError("no file to open a second connection to")
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=BUSY_TIMEOUT_MS / 1000,
                               isolation_level=None)
        conn.create_function("moum_fold_path", 1, fold_path, deterministic=True)
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        return conn

    def data_version_unchanged(self, wait: float = 0.05) -> bool:
        """True when PRAGMA data_version on the shared connection still has the value the
        change poll saw last (no outside commit is waiting to be noticed). False when that
        cannot be told within `wait` seconds (the lock is busy)."""
        if self.in_memory or self.closed or self._data_version is None:
            return False
        if not self._lock.acquire(timeout=wait):
            return False
        try:
            if self.closed:
                return False
            return self._conn.execute("PRAGMA data_version").fetchone()[0] == self._data_version
        except sqlite3.Error:
            return False
        finally:
            self._lock.release()

    def commit_side_write(self, side: sqlite3.Connection, absorb: bool, wait: float = 0.2) -> bool:
        """Commit `side` (a connection from open_side_connection, inside its write
        transaction). With `absorb`, the change poll is told about this commit so it does not
        reload everything for our own write. The commit comes first and the store's lock after
        it, so this never holds the write lock while waiting for the store's lock (moum deck's
        own writes take them the other way round). Absorbed only when nobody else committed
        since ours: `side`'s data_version (it moves for every other connection's commit, the
        shared one's included) is the same after reading the shared connection's as it was
        just before our commit. True when absorbed; False means the next poll reloads as for
        an outside change (always safe)."""
        before = None
        if absorb:
            try:
                before = side.execute("PRAGMA data_version").fetchone()[0]   # nobody else can commit now
            except sqlite3.Error:
                before = None
        side.commit()
        if before is None or self.closed or not self._lock.acquire(timeout=wait):
            return False
        try:
            if self.closed:
                return False
            version = self._conn.execute("PRAGMA data_version").fetchone()[0]
            if side.execute("PRAGMA data_version").fetchone()[0] != before:
                return False             # another commit came after ours: the poll must see it
            self._data_version = version
            return True
        except sqlite3.Error:
            return False
        finally:
            self._lock.release()

    def refresh_cached_tracks(self, track_ids) -> None:
        """Bring the shared in-memory Tracks for `track_ids` up to date with their rows after
        another connection of ours changed them (player_changes). Call it on the thread that
        owns the cached list (the window's)."""
        if self._tracks_cache is None or self.closed:
            return
        ids = [i for i in track_ids if i in self._tracks_by_id]
        with self._lock:
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                rows = self._conn.execute(
                    f"SELECT * FROM tracks WHERE id IN ({','.join('?' * len(part))})", part).fetchall()
                for row in rows:
                    cached = self._tracks_by_id.get(row["id"] if hasattr(row, "keys") else row[0])
                    if cached is not None:
                        self._patch_track(cached, row)

    def refresh_cached_track(self, cur, track_id: int):
        """Inside immediate_transaction: bring the shared in-memory Track up to date with its
        row after a direct UPDATE (as update_track_fields does)."""
        cached = self._tracks_by_id.get(track_id) if self._tracks_cache is not None else None
        if cached is not None:
            row = cur.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
            if row is not None:
                self._patch_track(cached, row)

    def find_track_for_rel_path(self, rel_path: str) -> Track | None:
        """The track another app (moum player) means by `rel_path`: the same string as
        tracks.rel_path, else - on Windows only - the same path ignoring `\\` vs `/` and
        case (os.path.normcase). Used for rescan_requests and player_changes alike."""
        with self._lock:
            track_id = track_id_for_rel_path(self._conn, rel_path)
        return self.get_track(track_id) if track_id is not None else None

    def delete_track(self, track_id: int):
        with self._cursor() as cur:
            self._touch_playlists(cur, "id IN (SELECT playlist_id FROM playlist_tracks WHERE track_id = ?)",
                                  (track_id,))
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
                release = (", ".join(f"COALESCE({c}, '')" for c in RELEASE_COLUMNS)
                           if self.has_release_columns else "'', '', ''")
                rows = self._conn.execute(
                    "SELECT id, rel_path, title, artist, album, genre, year, duration_sec, bpm, musical_key, "
                    "rating, comment, added_at, COALESCE(file_added_at, ''), file_format, bitrate, "
                    f"has_artwork, track_number, disc_number, {release} FROM tracks ORDER BY id").fetchall()
                # positional (Track's field order) - several times faster than row["name"] lookups
                self._tracks_cache = [Track(*r[:16], bool(r[16]), *r[17:]) for r in rows]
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
            **({c: row[c] or "" for c in RELEASE_COLUMNS} if self.has_release_columns else {}),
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
    def _touch_playlists(self, cur, where: str, params: tuple):
        """playlists.updated_at = now (ISO UTC) for the rows `where` selects - moum player reads
        it to see that a playlist changed. Same transaction as the change itself."""
        if self.has_playlist_updated_at:
            cur.execute(f"UPDATE playlists SET updated_at = ? WHERE {where}", (_now(), *params))

    def create_playlist(self, name: str) -> int:
        with self._cursor() as cur:
            now = _now()
            if self.has_playlist_updated_at:
                cur.execute("INSERT INTO playlists (name, created_at, updated_at) VALUES (?, ?, ?)", (name, now, now))
            else:
                cur.execute("INSERT INTO playlists (name, created_at) VALUES (?, ?)", (name, now))
            return cur.lastrowid

    def delete_playlist(self, playlist_id: int):
        with self._cursor() as cur:
            cur.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))

    def rename_playlist(self, playlist_id: int, name: str):
        with self._cursor() as cur:
            cur.execute("UPDATE playlists SET name = ? WHERE id = ?", (name, playlist_id))
            self._touch_playlists(cur, "id = ?", (playlist_id,))

    def set_playlist_tracks(self, playlist_id: int, track_ids: list[int]):
        """Replace the playlist's contents (adding, removing and reordering all come here)."""
        with self._cursor() as cur:
            cur.execute("DELETE FROM playlist_tracks WHERE playlist_id = ?", (playlist_id,))
            cur.executemany(
                "INSERT INTO playlist_tracks (playlist_id, track_id, position) VALUES (?,?,?)",
                [(playlist_id, tid, i) for i, tid in enumerate(track_ids)],
            )
            self._touch_playlists(cur, "id = ?", (playlist_id,))

    def playlist_updated_at(self, playlist_id: int) -> str | None:
        """When the playlist last changed (ISO UTC); None when unknown (never changed since the
        column was added, or the column is missing)."""
        if not self.has_playlist_updated_at:
            return None
        rows = self._query("SELECT updated_at FROM playlists WHERE id = ?", (playlist_id,))
        return rows[0]["updated_at"] if rows else None

    def get_playlist(self, playlist_id: int) -> PlaylistInfo | None:
        """One playlist (name + track ids in playlist order), or None if it does not exist."""
        rows = self._query(f"SELECT id, name, created_at{self._origin_col} FROM playlists WHERE id = ?", (playlist_id,))
        if not rows:
            return None
        track_rows = self._query(
            "SELECT track_id FROM playlist_tracks WHERE playlist_id = ? ORDER BY position", (playlist_id,))
        return PlaylistInfo(id=rows[0]["id"], name=rows[0]["name"], created_at=rows[0]["created_at"],
                            track_ids=[t["track_id"] for t in track_rows], origin=self._origin_of(rows[0]))

    def get_playlist_tracks(self, playlist_id: int) -> list[Track]:
        """The playlist's tracks (full `Track` rows: title/artist/album/bpm/musical_key/
        duration_sec ...) in playlist order. Empty list for an unknown playlist."""
        rows = self._query(
            """SELECT t.* FROM playlist_tracks pt JOIN tracks t ON t.id = pt.track_id
               WHERE pt.playlist_id = ? ORDER BY pt.position""", (playlist_id,))
        return [self._row_to_track(r) for r in rows]

    def list_playlists(self) -> list[PlaylistInfo]:
        rows = self._query(f"SELECT id, name, created_at{self._origin_col} FROM playlists ORDER BY name")
        members: dict[int, list[int]] = {}
        for r in self._query("SELECT playlist_id, track_id FROM playlist_tracks ORDER BY playlist_id, position"):
            members.setdefault(r["playlist_id"], []).append(r["track_id"])
        return [PlaylistInfo(id=r["id"], name=r["name"], created_at=r["created_at"],
                             track_ids=members.get(r["id"], []), origin=self._origin_of(r)) for r in rows]

    @property
    def _origin_col(self) -> str:
        return ", origin" if self.has_playlist_origin else ""

    def _origin_of(self, row) -> str:
        if not self.has_playlist_origin:
            return "deck"
        return "player" if row["origin"] == "player" else "deck"

    def duplicate_playlist(self, playlist_id: int, name: str) -> int | None:
        """A deck playlist with the same tracks (e.g. to edit a copy of moum player's)."""
        playlist = self.get_playlist(playlist_id)
        if playlist is None:
            return None
        new_id = self.create_playlist(name)
        self.set_playlist_tracks(new_id, playlist.track_ids)
        return new_id

    # ---- play history (F-15) -----------------------------------------------------
    HISTORY_SOURCE_DECK = "deck"        # a track loaded onto a deck here (record_play)
    HISTORY_SOURCE_PLAYER = "player"    # a track moum player actually played

    def record_play(self, track_id: int):
        with self._cursor() as cur:
            if self.has_history_source:
                cur.execute("INSERT INTO play_history (track_id, played_at, source) VALUES (?, ?, ?)",
                            (track_id, _now(), self.HISTORY_SOURCE_DECK))
            else:
                cur.execute("INSERT INTO play_history (track_id, played_at) VALUES (?, ?)", (track_id, _now()))

    def get_history(self, limit: int = 200, sources: tuple[str, ...] | None = (HISTORY_SOURCE_DECK,)
                    ) -> list[tuple[int, str]]:
        """(track_id, played_at), newest first. By default only moum deck's own entries (tracks
        loaded onto a deck) - what the Recent view always meant; moum player's plays are kept in
        the same table with source='player'. `sources=None`: every entry. A row without a
        source (written by something that set it NULL) counts as 'deck'."""
        if sources is None or not self.has_history_source:
            rows = self._query(
                "SELECT track_id, played_at FROM play_history ORDER BY played_at DESC LIMIT ?", (limit,))
        else:
            marks = ",".join("?" * len(sources))
            rows = self._query(
                f"SELECT track_id, played_at FROM play_history WHERE COALESCE(source, 'deck') IN ({marks}) "
                "ORDER BY played_at DESC LIMIT ?", (*sources, limit))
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

    def max_source_id(self) -> int:
        return self._query("SELECT COALESCE(MAX(id), 0) AS m FROM library_sources")[0]["m"]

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
                # playlists losing entries through the cascade below changed too
                self._touch_playlists(cur, f"id IN (SELECT DISTINCT playlist_id FROM playlist_tracks "
                                           f"WHERE track_id IN ({marks}))", tuple(chunk))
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

    # ---- re-read requests from another app (moum player, R2) ---------------------------------
    def pending_rescan_requests(self) -> list[tuple[str, str]]:
        """(rel_path, requested_at) of every waiting request, oldest first; [] when the table
        is not there (read-only file)."""
        if not self.has_rescan_requests:
            return []
        rows = self._query("SELECT rel_path, requested_at FROM rescan_requests ORDER BY requested_at, rel_path")
        return [(r["rel_path"], r["requested_at"]) for r in rows]

    def clear_rescan_requests(self, handled: list[tuple[str, str]]):
        """Delete the requests that were handled - only while requested_at is unchanged: a file
        requested again during the re-read keeps its (newer) row for the next pass."""
        if not handled or not self.has_rescan_requests:
            return
        with self._cursor() as cur:
            cur.executemany("DELETE FROM rescan_requests WHERE rel_path = ? AND requested_at = ?", handled)
