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
BEGIN IMMEDIATE transaction, so rows kept for later never make a pass read the same rows again
and a large first hand-over does not hold the window for long (the caller runs one batch per
event-loop turn - see apply_batch).
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .db import LibraryStore, track_id_for_rel_path

logger = logging.getLogger(__name__)

BATCH_ROWS = 500
KEEP_MISSING_TRACK_DAYS = 30
KEEP_UNKNOWN_KIND_DAYS = 90
MAX_VALUE_BYTES = 1_000_000
MAX_PLAYLIST_TRACKS = 10_000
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

    @property
    def changed(self) -> bool:
        return bool(self.rating_track_ids) or self.history_changed or self.playlists_changed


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
                limit: int = BATCH_ROWS) -> BatchResult:
    """Apply the next `limit` rows with id > after_id, in one transaction."""
    now = now or datetime.now(timezone.utc)
    result = BatchResult(last_id=after_id)
    if not available(store):
        return result
    with store.immediate_transaction() as cur:
        rows = cur.execute(
            "SELECT id, kind, rel_path, value, requested_at FROM player_changes "
            "WHERE id > ? ORDER BY id LIMIT ?", (after_id, limit)).fetchall()
        result.full = len(rows) >= limit
        done: list[int] = []
        for row in rows:
            row_id, kind = row[0], row[1]
            result.last_id = max(result.last_id, row_id)
            cur.execute("SAVEPOINT player_change")
            try:
                outcome = _apply_row(store, cur, row, now, result)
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
    return result


def apply_all(store: LibraryStore, now: datetime | None = None, limit: int = BATCH_ROWS) -> BatchResult:
    """Every batch in a row (tests, scripts); the window runs apply_batch one batch per turn."""
    total = BatchResult()
    after = 0
    while True:
        part = apply_batch(store, after, now=now, limit=limit)
        total.merge(part)
        if not part.full or part.last_id <= after:
            return total
        after = part.last_id


def _keep_or_expire(requested: datetime, now: datetime, days: int) -> str:
    return "expired" if now - requested > timedelta(days=days) else "kept"


def _apply_row(store: LibraryStore, cur, row, now: datetime, result: BatchResult) -> str:
    _row_id, kind, rel_path, value, requested_at = row
    requested = _parse_time(requested_at)
    if requested is None:
        raise _Invalid(f"requested_at is not an ISO time: {requested_at!r}")
    if value is not None and len(str(value).encode("utf-8", "replace")) > MAX_VALUE_BYTES:
        raise _Invalid("value larger than 1 MB")
    if kind not in KNOWN_KINDS:
        return _keep_or_expire(requested, now, KEEP_UNKNOWN_KIND_DAYS)
    if kind == "rating":
        text = str(value).strip() if value is not None else ""
        if not _RATING.match(text):
            raise _Invalid(f"rating is not 0-5: {value!r}")
        track_id = track_id_for_rel_path(cur, rel_path or "")
        if track_id is None:
            return _keep_or_expire(requested, now, KEEP_MISSING_TRACK_DAYS)
        cur.execute("UPDATE tracks SET rating = ? WHERE id = ?", (int(text), track_id))
        store.refresh_cached_track(cur, track_id)
        result.rating_track_ids.add(track_id)
        return "applied"
    if kind == "played":
        played = _parse_time(value)
        if played is None:
            raise _Invalid(f"played time is not an ISO time: {value!r}")
        if played - now > FUTURE_SLACK:
            raise _Invalid(f"played time is in the future: {value!r}")
        track_id = track_id_for_rel_path(cur, rel_path or "")
        if track_id is None:
            return _keep_or_expire(requested, now, KEEP_MISSING_TRACK_DAYS)
        stamp = str(value).strip()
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
    for rel in tracks:
        tid = track_id_for_rel_path(cur, rel)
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
    cur.executemany("INSERT INTO playlist_tracks (playlist_id, track_id, position) VALUES (?, ?, ?)",
                    [(playlist_id, tid, i) for i, tid in enumerate(ids)])
    if store.has_playlist_updated_at:
        cur.execute("UPDATE playlists SET updated_at = ? WHERE id = ?", (stamp, playlist_id))
    result.playlists_changed = True
    return "applied"
