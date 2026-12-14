"""Aggregates the local library store plus one store per currently-mounted USB drive
into a single searchable view, while keeping each store's `Track.id` meaningful only
within its own store (F-16: a USB's cue points/loops/grid/playlists stay on that drive).
"""
from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .db import LibraryStore, open_store
from .models import Track
from .paths import local_library_db_path, track_file_path, usb_store_db_path

logger = logging.getLogger(__name__)

# a locked-at-start-up library is tried again from the GUI thread (MainWindow, every 10 s): one
# attempt gives up after this long instead of the usual busy wait, so the window never stalls
REOPEN_TIMEOUT_MS = 50


@dataclass
class ResolvedTrack:
    store_key: str          # "local" or a USB mountpoint
    store: LibraryStore
    store_root: Path | None  # None for the local store (rel_path is already absolute)
    track: Track

    @property
    def abs_path(self) -> Path:
        return track_file_path(self.store_root, self.track.rel_path)


class BrowseRows:
    """The playable tracks of every store as ResolvedTracks - what the library list shows
    before search / playlist filtering. Built by `LibraryManager.browse()`; treat as read-only."""

    def __init__(self, rows: list[ResolvedTrack]):
        self.rows = rows
        self._by_key: dict[tuple[str, int], ResolvedTrack] | None = None
        self._by_object: dict[int, ResolvedTrack] | None = None
        self._by_id_path: dict[tuple, ResolvedTrack] | None = None
        self.counts: dict[str, int] = {}
        for r in rows:
            self.counts[r.store_key] = self.counts.get(r.store_key, 0) + 1

    def lookup(self, store_key: str, track_id: int) -> ResolvedTrack | None:
        if self._by_key is None:
            self._by_key = {(r.store_key, r.track.id): r for r in self.rows}
        return self._by_key.get((store_key, track_id))

    def find(self, track_id: int, rel_path: str) -> ResolvedTrack | None:
        """The first row with this (id, rel_path) - what a bare Track from the list refers to."""
        if self._by_id_path is None:
            self._by_id_path = {}
            for r in self.rows:
                self._by_id_path.setdefault((r.track.id, r.track.rel_path), r)
        return self._by_id_path.get((track_id, rel_path))

    def for_track(self, track: Track) -> ResolvedTrack | None:
        """The row built around this very Track object."""
        if self._by_object is None:
            self._by_object = {id(r.track): r for r in self.rows}
        return self._by_object.get(id(track))


class LazyPaths(Sequence):
    """Absolute file path (str) per ResolvedTrack, built when a row asks (album art of the
    rows on screen) instead of for all 20,000 rows on every refresh."""

    def __init__(self, rows: list[ResolvedTrack]):
        self._rows = rows
        self._done: dict[int, str] = {}

    def __len__(self):
        return len(self._rows)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[j] for j in range(*i.indices(len(self._rows)))]
        path = self._done.get(i)
        if path is None:
            path = self._done[i] = str(self._rows[i].abs_path)
        return path


def _maybe_unplayable(rel_path: str) -> bool:
    return rel_path.lower().endswith((".m4a", ".alac"))


class LibraryManager:
    def __init__(self):
        self.stores: dict[str, tuple[LibraryStore, Path | None]] = {}
        self._browse: tuple[tuple, BrowseRows] | None = None
        # (kind, mountpoint-or-"", detail) of things worth telling the user: a damaged local
        # database that was replaced, a newer-version USB library ... (UI: take_problems())
        self.problems: list[tuple[str, str, str]] = []
        self._open_local()

    def take_problems(self) -> list[tuple[str, str, str]]:
        out, self.problems = self.problems, []
        return out

    def _open_local(self):
        # store_root=None marks the local (non-portable) store: rel_path holds a full
        # absolute path directly, since local tracks are not expected to move PCs.
        # WAL (concurrent readers such as moum player) for this store only - USB stores below
        # keep the rollback journal (removable FAT/exFAT media, taken to other machines)
        store, problem = open_store(local_library_db_path(), wal=True)
        self.stores["local"] = (store, None)
        if problem:
            # "local_in_use": damaged, and another app (moum player) holds the file open;
            # "local_locked": only busy - reopen_local_if_free() takes the real file later
            kind = "local_in_use" if store.damaged_in_use else "local_locked" if store.locked_fallback else "local"
            self.problems.append((kind, "", problem))
        elif store.newer_schema:
            self.problems.append(("newer", "", ""))

    def waiting_for_local(self) -> bool:
        """The local library is a stand-in because the real file was locked at start-up, and
        nothing has been written to the stand-in yet (so switching loses nothing)."""
        store = self.stores["local"][0]
        return store.in_memory and store.locked_fallback and store.untouched()

    def reopen_local_if_free(self) -> bool:
        """While waiting_for_local(): try the real local library again; True when it is open now
        (the stand-in is closed - callers refresh what they show). Runs on the GUI thread, so a
        still-locked file is given up on after REOPEN_TIMEOUT_MS instead of the usual busy wait."""
        if not self.waiting_for_local():
            return False
        try:
            real = LibraryStore(local_library_db_path(), wal=True, open_timeout_ms=REOPEN_TIMEOUT_MS)
        except (sqlite3.Error, OSError) as exc:
            logger.info("local library still not available: %s", exc)
            return False
        stand_in = self.stores["local"][0]
        self.stores["local"] = (real, None)
        self._browse = None
        stand_in.close()
        logger.info("local library opened after it was in use at start-up")
        if real.newer_schema:
            self.problems.append(("newer", "", ""))
        return True

    def add_usb_store(self, mountpoint: str, create: bool = False) -> bool:
        """Open the moum deck library of a USB drive that has one (`<drive>/.moum_deck/library.db`);
        False for any other drive, which is left untouched - a camera's SD card or a read-only
        medium gets no folder written to it. `create`: make the library when it is missing."""
        if mountpoint in self.stores:          # already open (duplicate plug event)
            return True
        root = Path(mountpoint)
        db_path = usb_store_db_path(root)
        if not create and not db_path.is_file():
            return False
        store, _problem = open_store(db_path, allow_recreate=False)   # raises LibraryOpenError
        self.stores[mountpoint] = (store, root)
        if store.newer_schema:
            self.problems.append(("newer", mountpoint, ""))
        return True

    def remove_usb_store(self, mountpoint: str):
        entry = self.stores.pop(mountpoint, None)
        if entry:
            entry[0].close()

    def close_all(self):
        for store, _ in self.stores.values():
            store.close()

    def poll_local_external_change(self) -> bool:
        """The local library was changed by another process since the last poll (see
        LibraryStore.poll_external_change). Nothing is reloaded here: the caller picks a
        quiet moment and calls reload_local_after_external_change(). USB stores are not
        polled (only moum deck writes them; a pulled drive must not be touched by a timer)."""
        entry = self.stores.get("local")
        return entry is not None and entry[0].poll_external_change()

    def reload_local_after_external_change(self):
        """Drop the local store's in-memory track list (and with it the browse() cache, whose
        stamp follows tracks_generation), so the next browse() reads the rows as they are now."""
        entry = self.stores.get("local")
        if entry is not None:
            entry[0].invalidate_track_cache()

    def search_all(self, query: str = "", sort_by: str = "title", descending: bool = False,
                   playable_only: bool = True) -> list[ResolvedTrack]:
        """Tracks of every store. `playable_only`: leave out files this machine can't decode
        (m4a / ALAC without ffmpeg) - they stay in the library database and come back once
        ffmpeg is installed."""
        from ..audio.decode import playable_here

        out: list[ResolvedTrack] = []
        for key, (store, root) in self.stores.items():
            for track in store.search(query=query, sort_by=sort_by, descending=descending):
                if playable_only and not playable_here(track.rel_path):
                    continue
                out.append(ResolvedTrack(store_key=key, store=store, store_root=root, track=track))
        return out

    # ---- fast paths for the library list (cached, no per-row file / Path work) ------------------
    def browse(self, playable_only: bool = True) -> BrowseRows:
        """Every store's tracks, cached until a store's set of tracks changes (scan, delete,
        USB plugged / removed). `playable_only` as in search_all()."""
        from ..audio.decode import playable_here

        stamp = (playable_only,) + tuple((key, id(store), store.tracks_generation_now())
                                         for key, (store, _root) in list(self.stores.items()))
        cached = self._browse
        if cached is not None and cached[0] == stamp:
            return cached[1]
        rows: list[ResolvedTrack] = []
        for key, (store, root) in list(self.stores.items()):
            for track in list(store.all_tracks()):
                if playable_only and _maybe_unplayable(track.rel_path) and not playable_here(track.rel_path):
                    continue
                rows.append(ResolvedTrack(store_key=key, store=store, store_root=root, track=track))
        snapshot = BrowseRows(rows)
        # the generation is read again: loading the store's tracks bumps it the first time
        stamp = (playable_only,) + tuple((key, id(store), store.tracks_generation_now())
                                         for key, (store, _root) in list(self.stores.items()))
        self._browse = (stamp, snapshot)
        return snapshot

    def history(self, limit: int = 1000) -> list[tuple[str, int, str]]:
        """Recently played tracks of every store (a USB track is recorded in its own drive's
        store), newest first: (store_key, track_id, played_at)."""
        merged: list[tuple[str, int, str]] = []
        for key, (store, _root) in list(self.stores.items()):
            try:
                merged.extend((key, tid, played) for tid, played in store.get_history(limit=limit))
            except Exception:  # noqa: BLE001 - a drive pulled while we read
                continue
        merged.sort(key=lambda e: e[2], reverse=True)
        return merged[:limit]

    def rebind(self, resolved: ResolvedTrack) -> ResolvedTrack | None:
        """A ResolvedTrack whose store was closed (USB drive removed) and is open again after
        the drive came back: the same track in the new store object (None while the drive is
        not mounted / the track is gone)."""
        entry = self.stores.get(resolved.store_key)
        if entry is None:
            return None
        store, root = entry
        if store is resolved.store:
            return resolved
        track = store.get_track_by_path(resolved.track.rel_path)
        if track is None:
            return None
        return ResolvedTrack(store_key=resolved.store_key, store=store, store_root=root, track=track)

    def get(self, store_key: str) -> tuple[LibraryStore, Path] | None:
        return self.stores.get(store_key)
