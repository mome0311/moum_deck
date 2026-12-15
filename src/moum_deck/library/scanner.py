"""Folder scan -> tag read -> library upsert (F-14). Tag-only (uses mutagen, not a full
decode) so scanning a few thousand tracks stays fast; BPM/key/waveform analysis is a
separate, heavier pass (see analysis_pipeline.py) run lazily per track.
"""
from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..audio.decode import SUPPORTED_EXTENSIONS
from .db import LibraryStore, WriteCancelled, _is_locked
from .models import Track
from .paths import track_file_path
from .tags import TAG_SCHEMA_VERSION, read_tags as _read_tags

logger = logging.getLogger(__name__)

_META_KEY = "tag_schema"


@dataclass
class ScanResult:
    added_or_updated: list[Path] = field(default_factory=list)
    skipped_unsupported: list[Path] = field(default_factory=list)
    failed: list[tuple[Path, str]] = field(default_factory=list)
    cancelled: bool = False
    # files left for the next scan because another app kept the library file locked too long
    # (the scan stops writing after the first batch that could not wait it out)
    deferred: list[Path] = field(default_factory=list)
    # moum player's "_original" folders (its spare copies) the scan did not go into
    skipped_original: list[Path] = field(default_factory=list)


def needs_retag(store: LibraryStore) -> bool:
    """True when this store has rows that were last tag-read by an older tag reader."""
    try:
        stale = int(store.get_meta(_META_KEY, "0") or 0) < TAG_SCHEMA_VERSION
    except ValueError:
        stale = True
    return stale and not store.is_empty()


@dataclass
class RetagResult:
    updated: int = 0
    missing: int = 0
    failed: int = 0
    cancelled: bool = False
    added_or_updated: list = field(default_factory=list)   # unused; keeps the job summary generic


def tag_fields(fresh, release_columns: bool = True) -> dict:
    """The `tracks` columns that come from a file's tags (what a re-read may overwrite). BPM,
    key, rating, comment, cues, loops, grid and playlists are never in here.
    `release_columns`: the store has album_artist / label / catalog_no (R3)."""
    fields = dict(title=fresh.title, artist=fresh.artist, album=fresh.album, genre=fresh.genre,
                  year=fresh.year, has_artwork=int(fresh.has_artwork),
                  track_number=fresh.track_number, disc_number=fresh.disc_number)
    if release_columns:
        fields.update(album_artist=fresh.album_artist, label=fresh.label, catalog_no=fresh.catalog_no)
    return fields


def _write_tag_fields(store: LibraryStore, track, fresh):
    store.update_track_fields(track.id, **tag_fields(fresh, store.has_release_columns))
    if not track.file_added_at and fresh.file_added_at:   # keep an iTunes date
        store.update_track_fields(track.id, file_added_at=fresh.file_added_at)


# A request whose file keeps failing (broken tags, file stuck open) is dropped after this many
# failed passes (the window retries about every 45 s, so roughly 4 minutes). Counted in memory
# per (path, requested_at): a restart counts afresh, a newer request from the player starts over.
MAX_RESCAN_ATTEMPTS = 5
_rescan_failures: dict[tuple[str, str], int] = {}


def apply_rescan_requests(store: LibraryStore, store_root: Path | None = None,
                          progress: Callable[[int, int, str], None] | None = None,
                          should_cancel: Callable[[], bool] | None = None,
                          yield_sec: float = 0.0) -> RetagResult:
    """Re-read the tags of the files another app asked for (rescan_requests, R2) - only the
    tag columns (tag_fields), the same as a rescan of a changed file. The scan_state mtime is
    brought up to date so the next manual Rescan does not read them again. Requests for paths
    that are not in the library, or whose file is not there right now, are dropped (a later
    Rescan still sees a changed file by its mtime). A file that cannot be opened at the moment
    (still being written) keeps its request and is retried, up to MAX_RESCAN_ATTEMPTS passes,
    then dropped."""
    result = RetagResult()
    requests = store.pending_rescan_requests()
    live = set(requests)          # failure counts of requests that were replaced / are gone: forget
    for k in [k for k in _rescan_failures if k not in live]:
        _rescan_failures.pop(k, None)
    if not requests:
        return result
    handled: list[tuple[str, str]] = []
    total = len(requests)
    if progress is not None:
        progress(0, total, "")
    for done, (rel_path, requested_at) in enumerate(requests, start=1):
        if should_cancel is not None and should_cancel():
            result.cancelled = True
            break
        track = store.find_track_for_rel_path(rel_path)
        path = track_file_path(store_root, track.rel_path if track is not None else rel_path)
        try:
            if track is None:
                logger.info("re-read request for a path not in the library: %s", path.name)
                handled.append((rel_path, requested_at))
            elif not path.is_file():
                result.missing += 1
                handled.append((rel_path, requested_at))
            else:
                mtime = path.stat().st_mtime
                _write_tag_fields(store, track, _read_tags(path, strict=True))
                store.set_scan_mtime(track.rel_path, mtime)
                result.updated += 1
                handled.append((rel_path, requested_at))
                if yield_sec:
                    time.sleep(yield_sec)
        except Exception:  # noqa: BLE001 - one bad file must not stop the others; retried next time
            logger.debug("re-read failed for %s", path.name, exc_info=True)
            key = (rel_path, requested_at)
            _rescan_failures[key] = _rescan_failures.get(key, 0) + 1
            if _rescan_failures[key] >= MAX_RESCAN_ATTEMPTS:
                logger.warning("giving up re-reading %s after %d failed attempts; request dropped",
                               path.name, _rescan_failures[key])
                handled.append((rel_path, requested_at))
            result.failed += 1
        if progress is not None:
            progress(done, total, path.name)
    for key in handled:
        _rescan_failures.pop(key, None)
    store.clear_rescan_requests(handled)
    return result


def retag_store(store: LibraryStore, store_root: Path | None,
                progress: Callable[[int, int, str], None] | None = None,
                should_cancel: Callable[[], bool] | None = None,
                yield_sec: float = 0.0) -> RetagResult:
    """Re-read the tags of every track already in `store` (one-time upgrade after
    TAG_SCHEMA_VERSION changed; rescans skip unchanged files by mtime, so they would never
    pick the new fields up). Only tag fields are written - BPM, key, rating, comment, cues
    and playlists stay. Files not reachable right now (unplugged drive, moved folder) count
    as `missing` and are left untouched. The store is marked up to date only if the run
    was not cancelled."""
    result = RetagResult()
    tracks = store.search()
    total = len(tracks)
    if progress is not None:
        progress(0, total, "")
    for done, track in enumerate(tracks, start=1):
        if should_cancel is not None and should_cancel():
            result.cancelled = True
            break
        path = track_file_path(store_root, track.rel_path)
        try:
            if not path.is_file():
                result.missing += 1
            else:
                _write_tag_fields(store, track, _read_tags(path))
                result.updated += 1
                if yield_sec:
                    time.sleep(yield_sec)
        except Exception:  # noqa: BLE001 - one bad file must not abort the pass
            logger.debug("retag failed for %s", path.name, exc_info=True)
            result.failed += 1
        if progress is not None:
            progress(done, total, path.name)
    if not result.cancelled:
        store.set_meta(_META_KEY, str(TAG_SCHEMA_VERSION))
    return result


# Folders nobody keeps music in, that show up on USB sticks / system drives and hold copies of
# deleted or system-made audio files (recycle bin, macOS metadata ...).
_SKIP_DIRS = {"$recycle.bin", "system volume information", ".trashes", ".spotlight-v100", ".fseventsd",
              "__macosx", ".trash", ".temporaryitems", "found.000",
              # moum player keeps its spare copies of files in "_original" folders next to the
              # music (its request S1 / D-7): scanning them would list every such song twice
              "_original"}
ORIGINAL_DIR = "_original"


def in_original_folder(rel_path: str) -> bool:
    """The file sits inside one of moum player's "_original" folders (any level of the path
    given: pass the part *below* a scanned folder, as scans only skip the ones inside it)."""
    parts = re.split(r"[\\/]", rel_path or "")[:-1]
    return any(part.lower() == ORIGINAL_DIR for part in parts)


def is_junk_file(name: str) -> bool:
    """macOS "AppleDouble" sidecars (`._song.mp3`, written next to every file copied from a Mac
    to a FAT / exFAT stick) carry a music extension but are not audio."""
    return name.startswith("._")


def iter_files(root: Path, skipped_original: list | None = None):
    """Every file under `root` (files only), without following symlinks / junctions - a link
    pointing back up the tree must not loop - and without descending into recycle-bin / system
    folders. Unreadable folders are skipped silently. `skipped_original`: gets every
    "_original" folder that was left out."""
    stack = [str(root)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if (entry.name.lower() not in _SKIP_DIRS and not entry.is_symlink()
                            and not _is_junction(entry)):
                        stack.append(entry.path)
                    elif skipped_original is not None and entry.name.lower() == ORIGINAL_DIR:
                        skipped_original.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=True):     # a symlink to a single file is fine
                    yield Path(entry.path)
            except OSError:
                continue


def _is_junction(entry: os.DirEntry) -> bool:
    is_junction = getattr(entry, "is_junction", None)
    try:
        return bool(is_junction()) if is_junction is not None else False
    except OSError:
        return False


# a scan writes the tracks it read in batches: one transaction per SCAN_BATCH_FILES files, or
# sooner once the first unwritten one waited SCAN_BATCH_SEC (the library view shows them soon)
SCAN_BATCH_FILES = 50
SCAN_BATCH_SEC = 0.5


def _write_batch(store: LibraryStore, pending: list, result: "ScanResult", should_cancel=None) -> bool:
    """Write a scan batch in one transaction; False when the library file stayed locked (the
    batch is in `result.deferred`) or a Cancel came while waiting for it (`result.cancelled`,
    the batch is read again next time). A file that cannot be written (a bad value) must not
    cost the others theirs: then each is written on its own and only that one fails."""
    try:
        store.write_scanned([(track, mtime) for _path, track, mtime in pending], should_cancel)
        result.added_or_updated.extend(path for path, _t, _m in pending)
        return True
    except WriteCancelled:
        result.cancelled = True
        return False
    except Exception as exc:  # noqa: BLE001 - sorted out file by file below
        if _is_locked(exc):
            logger.warning("library file locked for too long; %d file(s) left for the next scan", len(pending))
            result.deferred.extend(path for path, _t, _m in pending)
            return False
    for i, (path, track, mtime) in enumerate(pending):
        try:
            store.write_scanned([(track, mtime)], should_cancel)
            result.added_or_updated.append(path)
        except WriteCancelled:
            result.cancelled = True
            return False
        except Exception as exc:  # noqa: BLE001 - one bad file must not abort the scan
            if _is_locked(exc):
                result.deferred.extend(p for p, _t, _m in pending[i:])
                return False
            result.failed.append((path, str(exc)))
    return True


def _still_to_read(paths: list[Path], store_root: Path | None, known_mtimes: dict) -> list[Path]:
    """The files of `paths` a scan would read (new or changed), without reading them."""
    out = []
    for path in paths:
        try:
            rel_path = str(path.relative_to(store_root)) if store_root is not None else str(path)
            if known_mtimes.get(rel_path) != path.stat().st_mtime:
                out.append(path)
        except (OSError, ValueError):
            out.append(path)
    return out


def scan_folder(store: LibraryStore, root: Path, store_root: Path | None,
                progress: Callable[[int, int, str], None] | None = None,
                should_cancel: Callable[[], bool] | None = None,
                yield_sec: float = 0.0) -> ScanResult:
    """Scan `root` and upsert tracks into `store`.

    `store_root=None` means the local (non-portable) store: `rel_path` is stored as the
    full absolute path, since local tracks are not expected to move to another machine.
    A concrete `store_root` (a USB volume's mountpoint) makes `rel_path` relative to it,
    so the USB store's cue points/loops/grid/playlists resolve correctly no matter which
    drive letter/mount point the OS assigns the drive on a different PC (F-16).

    `progress(done, total, current_name)` is called once with (0, total, "") after the
    files have been counted, then after every supported file (read or skipped as
    unchanged). `should_cancel()` is polled between files; when it returns True the scan
    stops early and `result.cancelled` is set (rows already written are kept).
    `yield_sec` sleeps that long after each file actually read, so a background scan
    leaves CPU/GIL to the audio thread.
    """
    result = ScanResult()
    root = Path(root)
    # A rescan of an already-scanned library otherwise re-reads every file's tags (two
    # mutagen.File() calls each, one for tags + one for artwork detection) even when
    # nothing changed - for a large collection that's most of the scan's cost. Skip
    # files whose mtime matches what was recorded last time they were actually read.
    known_mtimes = store.get_scan_mtimes()
    # rows written by this scan are read with the current tag reader: a store that was empty
    # needs no one-time retag pass later
    fresh_store = store.is_empty()

    # Pass 1: count (cheap - no tag reads) so the UI can show a determinate gauge.
    supported: list[Path] = []
    for path in iter_files(root, result.skipped_original):
        if should_cancel is not None and should_cancel():
            result.cancelled = True
            return result
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS or is_junk_file(path.name):
            result.skipped_unsupported.append(path)
            continue
        supported.append(path)
    supported.sort()
    total = len(supported)
    if progress is not None:
        progress(0, total, "")

    # tags read but not written yet: written together (one commit per batch, not two per file)
    pending: list[tuple[Path, Track, float]] = []
    pending_since = 0.0

    def flush() -> bool:
        ok = _write_batch(store, pending, result, should_cancel) if pending else True
        pending.clear()
        return ok

    for done, path in enumerate(supported, start=1):
        if should_cancel is not None and should_cancel():
            result.cancelled = True
            break
        try:
            rel_path = str(path.relative_to(store_root)) if store_root is not None else str(path)
            mtime = path.stat().st_mtime
            if known_mtimes.get(rel_path) != mtime:
                track = _read_tags(path)
                track.rel_path = rel_path
                if not pending:
                    pending_since = time.monotonic()
                pending.append((path, track, mtime))
                if yield_sec:
                    time.sleep(yield_sec)
        except Exception as exc:  # noqa: BLE001 - one bad file must not abort the scan
            result.failed.append((path, str(exc)))
        if pending and (len(pending) >= SCAN_BATCH_FILES
                        or time.monotonic() - pending_since >= SCAN_BATCH_SEC):
            if not flush():
                if not result.cancelled:   # locked too long: the rest waits for the next scan
                    result.deferred.extend(_still_to_read(supported[done:], store_root, known_mtimes))
                break
        if progress is not None:
            progress(done, total, path.name)
    else:
        flush()
    if result.cancelled and pending:
        flush()                # the tags already read are kept (one attempt, no wait)

    # an empty store needs no mark; after a long lock the mark is not worth another wait
    if fresh_store and not result.cancelled and not result.deferred and result.added_or_updated:
        try:
            store.set_meta(_META_KEY, str(TAG_SCHEMA_VERSION))
        except Exception as exc:  # noqa: BLE001 - only spares a later retag pass; never fails the scan
            logger.info("could not record the tag reader version after the scan: %s", exc)

    return result
