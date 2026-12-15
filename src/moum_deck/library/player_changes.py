"""Changes moum player hands over while moum deck may be running (D-4): the player_changes table.

moum player adds one row per change; moum deck reads them in id order, applies each with its
own write paths and deletes the rows it applied or could not use. Rows it cannot apply yet stay:
a rating / play for a track the deck has not scanned yet (tried again after every scan and at
start-up, dropped after KEEP_MISSING_TRACK_DAYS) and a kind this moum deck does not know (from
a newer moum player; dropped after KEEP_UNKNOWN_KIND_DAYS).

  kind             rel_path  value
  rating           track     '0'..'5'
  played           track     when it was played (ISO 8601 UTC)
  playlist         -         JSON {"key": "...", "name": "...", "tracks": ["<rel_path>", ...]}
  playlist_delete  -         JSON {"key": "..."}

One pass reads BATCH_ROWS rows at a time (id > the last id read), each batch in one
BEGIN IMMEDIATE transaction cut short after BATCH_SECONDS, so rows kept for later never make a
pass read the same rows again and no batch holds the write lock for long.

A pass runs on its own sqlite connection (open_side_connection), never on the store's shared
connection and never under the store's lock: the window runs it on a worker thread, so waiting
for moum player's write (up to the busy timeout) stops neither the window nor the store's other
users (scan, analysis, track loads). Paths are matched through one PathIndex per pass (the
Windows fold of every track path is built once, not once per path). The in-memory track list is
patched afterwards by whoever owns it (refresh_cached_tracks; the window does it on its thread).
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from . import db as _db
from .db import LibraryStore, fold_path

logger = logging.getLogger(__name__)

BATCH_ROWS = 500
BATCH_SECONDS = 0.1          # one transaction stops after this much work (the rest: next batch)
# between batches the write lock is let go this long, so a write of moum deck's own (it waits in
# SQLite's busy handler, which retries every few to 100 ms) gets its turn in a big hand-over
BATCH_PAUSE = 0.15
BUSY_SLICE = 0.25           # one wait for the write lock; apply_all repeats it up to the store's busy timeout
KEEP_MISSING_TRACK_DAYS = 30
KEEP_UNKNOWN_KIND_DAYS = 90
MAX_VALUE_BYTES = 1_000_000
MAX_PLAYLIST_TRACKS = 10_000
PREPARE_MIN_TRACKS = 200      # playlists this long have their tracks looked up before the write lock
FUTURE_SLACK = timedelta(days=1)
KNOWN_KINDS = ("rating", "played", "playlist", "playlist_delete")
_RATING = re.compile(r"^[0-5]$")


@dataclass
class BatchResult:
    last_id: int = 0          # the largest id read (where the next batch starts)
    full: bool = False        # BATCH_ROWS rows were read: there may be more
    applied: int = 0
    invalid: int = 0
    kept: int = 0
    expired: int = 0
    rating_track_ids: set[int] = field(default_factory=set)
    history_changed: bool = False
    playlists_changed: bool = False
    own_commit_absorbed: bool = True   # every commit of the pass was hidden from the change poll

    def merge(self, other: "BatchResult"):
        self.last_id = other.last_id
        self.full = other.full
        self.applied += other.applied
        self.invalid += other.invalid
        self.kept += other.kept
        self.expired += other.expired
        self.rating_track_ids |= other.rating_track_ids
        self.history_changed |= other.history_changed
        self.playlists_changed |= other.playlists_changed
        self.own_commit_absorbed &= other.own_commit_absorbed

    @property
    def changed(self) -> bool:
        return bool(self.rating_track_ids) or self.history_changed or self.playlists_changed


def exact_track_id(conn, rel_path: str) -> int | None:
    """tracks.id with exactly this rel_path (the UNIQUE index: cheap)."""
    row = conn.execute("SELECT id FROM tracks WHERE rel_path = ?", (rel_path,)).fetchone()
    return row[0] if row is not None else None


class PathIndex:
    """find_track_for_rel_path's matching for a whole pass: the exact path first, then - on
    Windows only - the path ignoring `\\` vs `/` and case, from a fold -> id table built on the
    first miss (one read of the track paths per pass instead of one full scan per path)."""

    def __init__(self):
        self._folded: dict[str, int] | None = None
        self._playlist_ids: dict[int, list[int]] = {}      # row id -> track ids, found before the write lock

    def prepare_playlists(self, conn, rows) -> None:
        """Look up the tracks of the playlist rows that are big enough to matter (a fraction of
        a second under the write lock); the rows that are not valid are left for _apply_row to
        reject. The ids are checked again against `tracks` when they are inserted."""
        self._playlist_ids.clear()
        for row in rows:
            if row[1] != "playlist":
                continue
            try:
                tracks = json.loads(row[3]).get("tracks")
            except (TypeError, ValueError, AttributeError):
                continue
            if isinstance(tracks, list) and len(tracks) >= PREPARE_MIN_TRACKS and all(isinstance(t, str) for t in tracks) \
                    and len(tracks) <= MAX_PLAYLIST_TRACKS:
                self._playlist_ids[row[0]] = self.lookup_many(conn, tracks)

    def take_playlist_ids(self, row_id: int):
        return self._playlist_ids.pop(row_id, None)

    def lookup(self, conn, rel_path: str) -> int | None:
        if not rel_path:
            return None
        track_id = exact_track_id(conn, rel_path)
        if track_id is None and _db.FOLD_PATHS:
            if self._folded is None:
                self._folded = {}
                for tid, rel in conn.execute("SELECT id, rel_path FROM tracks ORDER BY id"):
                    self._folded.setdefault(fold_path(rel), tid)     # the lowest id wins, as before
            track_id = self._folded.get(fold_path(rel_path))
        return track_id

    def lookup_many(self, conn, rel_paths: list[str]) -> list[int | None]:
        """lookup() for a whole list (a playlist): the exact paths in a few IN (...) reads of
        500 instead of one read per path, so a 10,000-track playlist holds the write lock for
        a fraction of the time."""
        exact: dict[str, int] = {}
        wanted = list(dict.fromkeys(p for p in rel_paths if p))
        for i in range(0, len(wanted), 500):
            part = wanted[i:i + 500]
            exact.update(conn.execute(f"SELECT rel_path, id FROM tracks WHERE rel_path IN ({','.join('?' * len(part))})",
                                      part).fetchall())
        out: list[int | None] = []
        for rel in rel_paths:
            tid = exact.get(rel) if rel else None
            if tid is None and rel:
                tid = self.lookup(conn, rel)       # the folded spelling (Windows), or None
            out.append(tid)
        return out


class _Invalid(Exception):
    """A row moum deck will never be able to use: logged and deleted."""


def _parse_time(text) -> datetime | None:
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        dt = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _json_value(value) -> dict:
    try:
        data = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise _Invalid(f"broken JSON ({exc})") from None
    if not isinstance(data, dict):
        raise _Invalid("JSON is not an object")
    key = data.get("key")
    if not isinstance(key, str) or not key.strip():
        raise _Invalid("missing key")
    return data


def available(store: LibraryStore) -> bool:
    return bool(getattr(store, "has_player_changes", False)) and not store.in_memory and not store.closed


def pending(store: LibraryStore) -> bool:
    """Any row at all (cheap; the window asks before it starts a pass)."""
    if not available(store):
        return False
    return bool(store._query("SELECT 1 FROM player_changes LIMIT 1"))


def apply_batch(store: LibraryStore, after_id: int = 0, now: datetime | None = None,
                limit: int = BATCH_ROWS, *, conn: sqlite3.Connection | None = None,
                paths: PathIndex | None = None, seconds: float = BATCH_SECONDS) -> BatchResult:
    """Apply the next rows with id > after_id (at most `limit`, stopping after `seconds` of
    work) in one transaction on `conn` (a side connection; one is opened and closed when not
    given). Does not touch the store's connection, lock or caches."""
    now = now or datetime.now(timezone.utc)
    result = BatchResult(last_id=after_id)
    if not available(store):
        return result
    own = conn is None
    if own:
        conn = store.open_side_connection()
    paths = paths or PathIndex()
    try:
        cur = conn.cursor()
        # Is an outside change waiting for the poll? Asked before the write lock (the store's
        # lock is never taken while this connection holds the write lock, so moum deck's own
        # writes, which hold the store's lock while they wait for the write lock, never wait
        # on us twice). A commit by anyone between the question and BEGIN IMMEDIATE moves this
        # connection's data_version, and then our commit is not absorbed (the poll reloads).
        side_version = _data_version(conn)
        clean = store.data_version_unchanged()
        # the rows are read, and a playlist's tracks looked up, before the write lock is taken: a
        # playlist of thousands of tracks then holds the lock for its inserts only
        rows = cur.execute(
            "SELECT id, kind, rel_path, value, requested_at FROM player_changes "
            "WHERE id > ? ORDER BY id LIMIT ?", (after_id, limit)).fetchall()
        paths.prepare_playlists(cur, rows)
        cur.execute("BEGIN IMMEDIATE")
        changes_before = conn.total_changes
        try:
            clean = clean and side_version is not None and _data_version(conn) == side_version
            started = time.monotonic()
            result.full = len(rows) >= limit
            done: list[int] = []
            for n, row in enumerate(rows):
                if n and time.monotonic() - started > seconds:
                    result.full = True             # the rest in the next batch
                    break
                row_id, kind = row[0], row[1]
                result.last_id = max(result.last_id, row_id)
                cur.execute("SAVEPOINT player_change")
                try:
                    outcome = _apply_row(store, cur, row, now, result, paths)
                except _Invalid as exc:
                    cur.execute("ROLLBACK TO player_change")
                    logger.warning("player_changes row %s (%s) not used: %s", row_id, kind, exc)
                    outcome = "invalid"
                except Exception:  # noqa: BLE001 - one bad row must not stop the others
                    cur.execute("ROLLBACK TO player_change")
                    logger.warning("player_changes row %s (%s) failed; dropped", row_id, kind, exc_info=True)
                    outcome = "invalid"
                cur.execute("RELEASE player_change")
                if outcome == "applied":
                    result.applied += 1
                    done.append(row_id)
                elif outcome == "invalid":
                    result.invalid += 1
                    done.append(row_id)
                elif outcome == "expired":
                    result.expired += 1
                    done.append(row_id)
                else:
                    result.kept += 1
            for i in range(0, len(done), 500):
                part = done[i:i + 500]
                cur.execute(f"DELETE FROM player_changes WHERE id IN ({','.join('?' * len(part))})", part)
            if conn.total_changes != changes_before:
                result.own_commit_absorbed = store.commit_side_write(conn, absorb=clean)
            else:
                conn.commit()                      # nothing written: nothing for the poll to see
        except BaseException:
            conn.rollback()
            raise
        finally:
            cur.close()
    finally:
        if own:
            conn.close()
    return result


def _data_version(conn: sqlite3.Connection) -> int | None:
    try:
        return conn.execute("PRAGMA data_version").fetchone()[0]
    except sqlite3.Error:
        return None


def apply_all(store: LibraryStore, now: datetime | None = None, limit: int = BATCH_ROWS, *,
              should_stop: Callable[[], bool] | None = None, refresh_cache: bool = True,
              pause: float = BATCH_PAUSE) -> BatchResult:
    """One pass: every batch in a row on one side connection and one PathIndex. The window
    runs it on a worker thread with refresh_cache=False and patches the cached tracks on its
    own thread (refresh_cached_tracks) when the pass is over."""
    total = BatchResult()
    if not available(store):
        return total
    after = 0
    conn = store.open_side_connection()
    # the wait for moum player's write is made in slices: a stop is heard within one slice
    conn.execute(f"PRAGMA busy_timeout = {int(BUSY_SLICE * 1000)}")
    paths = PathIndex()
    try:
        waited = time.monotonic()
        while True:
            try:
                part = apply_batch(store, after, now=now, limit=limit, conn=conn, paths=paths)
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) and "busy" not in str(exc):
                    raise
                if should_stop and should_stop():
                    break
                if time.monotonic() - waited >= _db.BUSY_TIMEOUT_MS / 1000:
                    raise                     # as long as one plain wait: the caller tries again later
                continue
            waited = time.monotonic()
            total.merge(part)
            if not part.full or part.last_id <= after or (should_stop and should_stop()):
                break
            after = part.last_id
            # let go of the write lock for a moment - only while a write of moum deck's own is
            # waiting for it, and only until that write is through
            end = time.monotonic() + pause
            while time.monotonic() < end and getattr(store, "writers_waiting", 1) > 0:
                if should_stop and should_stop():
                    break
                time.sleep(min(0.01, max(0.0, end - time.monotonic())))
            if should_stop and should_stop():
                break
    finally:
        conn.close()
    if refresh_cache and total.rating_track_ids:
        store.refresh_cached_tracks(total.rating_track_ids)
    return total


def _keep_or_expire(requested: datetime, now: datetime, days: int) -> str:
    return "expired" if now - requested > timedelta(days=days) else "kept"


def _apply_row(store: LibraryStore, cur, row, now: datetime, result: BatchResult, paths: PathIndex) -> str:
    _row_id, kind, rel_path, value, requested_at = row
    requested = _parse_time(requested_at)
    if requested is None:
        raise _Invalid(f"requested_at is not an ISO time: {requested_at!r}")
    if requested - now > FUTURE_SLACK:
        raise _Invalid(f"requested_at is in the future: {requested_at!r}")   # would never expire
    if value is not None and len(str(value).encode("utf-8", "replace")) > MAX_VALUE_BYTES:
        raise _Invalid("value larger than 1 MB")
    if kind not in KNOWN_KINDS:
        return _keep_or_expire(requested, now, KEEP_UNKNOWN_KIND_DAYS)
    if kind == "rating":
        text = str(value).strip() if value is not None else ""
        if not _RATING.match(text):
            raise _Invalid(f"rating is not 0-5: {value!r}")
        track_id = paths.lookup(cur, rel_path or "")
        if track_id is None:
            return _keep_or_expire(requested, now, KEEP_MISSING_TRACK_DAYS)
        cur.execute("UPDATE tracks SET rating = ? WHERE id = ?", (int(text), track_id))
        result.rating_track_ids.add(track_id)
        return "applied"
    if kind == "played":
        played = _parse_time(value)
        if played is None:
            raise _Invalid(f"played time is not an ISO time: {value!r}")
        if played - now > FUTURE_SLACK:
            raise _Invalid(f"played time is in the future: {value!r}")
        track_id = paths.lookup(cur, rel_path or "")
        if track_id is None:
            return _keep_or_expire(requested, now, KEEP_MISSING_TRACK_DAYS)
        # one spelling (UTC, isoformat): the history sorts by this text, and "Z" / "+00:00" /
        # "+09:00" for the same moment must count as the same play
        stamp = played.astimezone(timezone.utc).isoformat()
        if store.has_history_source:
            if cur.execute("SELECT 1 FROM play_history WHERE track_id = ? AND played_at = ? AND source = ?",
                           (track_id, stamp, store.HISTORY_SOURCE_PLAYER)).fetchone() is None:
                cur.execute("INSERT INTO play_history (track_id, played_at, source) VALUES (?, ?, ?)",
                            (track_id, stamp, store.HISTORY_SOURCE_PLAYER))
                result.history_changed = True
        elif cur.execute("SELECT 1 FROM play_history WHERE track_id = ? AND played_at = ?",
                         (track_id, stamp)).fetchone() is None:
            cur.execute("INSERT INTO play_history (track_id, played_at) VALUES (?, ?)", (track_id, stamp))
            result.history_changed = True
        return "applied"
    if not store.has_playlist_origin:
        raise _Invalid("this library cannot mark moum player's playlists")
    data = _json_value(value)
    key = data["key"].strip()
    if kind == "playlist_delete":
        cur.execute("DELETE FROM playlists WHERE origin = 'player' AND origin_key = ?", (key,))
        result.playlists_changed |= cur.rowcount > 0
        return "applied"
    name, tracks = data.get("name"), data.get("tracks")
    if not isinstance(name, str) or not name.strip():
        raise _Invalid("missing playlist name")
    if not isinstance(tracks, list) or not all(isinstance(t, str) for t in tracks):
        raise _Invalid("tracks is not a list of paths")
    if len(tracks) > MAX_PLAYLIST_TRACKS:
        raise _Invalid(f"more than {MAX_PLAYLIST_TRACKS} tracks")
    ids: list[int] = []
    seen: set[int] = set()
    prepared = paths.take_playlist_ids(_row_id)
    for tid in (prepared if prepared is not None else paths.lookup_many(cur, tracks)):
        if tid is not None and tid not in seen:       # a track the deck lacks is left out
            seen.add(tid)
            ids.append(tid)
    stamp = now.isoformat()
    found = cur.execute("SELECT id FROM playlists WHERE origin = 'player' AND origin_key = ?", (key,)).fetchone()
    if found is None:
        if store.has_playlist_updated_at:
            cur.execute("INSERT INTO playlists (name, created_at, updated_at, origin, origin_key) "
                        "VALUES (?, ?, ?, 'player', ?)", (name.strip(), stamp, stamp, key))
        else:
            cur.execute("INSERT INTO playlists (name, created_at, origin, origin_key) VALUES (?, ?, 'player', ?)",
                        (name.strip(), stamp, key))
        playlist_id = cur.lastrowid
    else:
        playlist_id = found[0]
        cur.execute("UPDATE playlists SET name = ? WHERE id = ?", (name.strip(), playlist_id))
    cur.execute("DELETE FROM playlist_tracks WHERE playlist_id = ?", (playlist_id,))
    if prepared is not None:        # looked up before the write lock: a track deleted since is left out
        cur.executemany("INSERT INTO playlist_tracks (playlist_id, track_id, position) "
                        "SELECT ?, id, ? FROM tracks WHERE id = ?",
                        [(playlist_id, i, tid) for i, tid in enumerate(ids)])
    else:
        cur.executemany("INSERT INTO playlist_tracks (playlist_id, track_id, position) VALUES (?, ?, ?)",
                        [(playlist_id, tid, i) for i, tid in enumerate(ids)])
    if store.has_playlist_updated_at:
        cur.execute("UPDATE playlists SET updated_at = ? WHERE id = ?", (stamp, playlist_id))
    result.playlists_changed = True
    return "applied"
