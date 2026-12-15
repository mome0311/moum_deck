"""Qt-free logic for long-running library jobs (bulk BPM analysis, iTunes import).

The UI layer owns the thread and relays the callbacks onto the GUI thread; everything
here is plain Python so it can be tested headless. Workers stay deliberately gentle:
one item at a time with a short pause between items so the audio thread keeps the CPU/GIL.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .analysis_pipeline import (ANALYSIS_VERSION, IMPORTED_GRID_VERSION, AnalysisError, analyze_and_store,
                                needs_analysis)
from .db import LibraryStore
from .models import Track

ProgressCb = Callable[[int, int, str], None]


@dataclass
class AnalysisItem:
    store_key: str
    store: LibraryStore
    store_root: Path | None
    track: Track


@dataclass
class BulkAnalysisResult:
    analyzed: int = 0
    skipped_up_to_date: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)   # (track title/path, message)
    cancelled: bool = False


def collect_unanalysed(items: Sequence[AnalysisItem]) -> list[AnalysisItem]:
    """Items whose stored beat grid is missing or from an older detector version, and
    tracks with an imported grid that were never analysed here (no key / waveform yet)."""
    states: dict[int, dict] = {}       # one beat-grid query per store, not one per track
    out = []
    for it in items:
        table = states.get(id(it.store))
        if table is None:
            table = states[id(it.store)] = it.store.beatgrid_states()
        state = table.get(it.track.id)
        if state is None or (state[0] < ANALYSIS_VERSION and (not state[1] or state[0] == IMPORTED_GRID_VERSION)):
            out.append(it)
    return out


def run_bulk_analysis(items: Sequence[AnalysisItem], progress: ProgressCb | None = None,
                      should_cancel: Callable[[], bool] | None = None,
                      on_item_done: Callable[[AnalysisItem], None] | None = None,
                      force: bool = False, pause_sec: float = 0.05,
                      analyze: Callable[..., Track] = analyze_and_store) -> BulkAnalysisResult:
    """Analyse `items` one by one. Unless `force`, an item that became up to date in the
    meantime (e.g. a deck load analysed it) is skipped instead of redone. A failing track
    is recorded in `result.failed` and the run continues. `progress(done, total, name)`
    is called with (0, total, "") first, then after each item."""
    result = BulkAnalysisResult()
    total = len(items)
    if progress is not None:
        progress(0, total, "")
    for done, item in enumerate(items, start=1):
        if should_cancel is not None and should_cancel():
            result.cancelled = True
            break
        name = item.track.title or Path(item.track.rel_path).name
        try:
            if not force and not needs_analysis(item.store.get_beatgrid(item.track.id)):
                result.skipped_up_to_date += 1
            else:
                analyze(item.store, item.store_root, item.track)
                result.analyzed += 1
                if on_item_done is not None:
                    on_item_done(item)
        except AnalysisError as exc:
            result.failed.append((name, str(exc)))
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop the batch
            result.failed.append((name, f"{type(exc).__name__}: {exc}"))
        if progress is not None:
            progress(done, total, name)
        if pause_sec:
            time.sleep(pause_sec)
    return result


@dataclass
class ImportResult:
    imported: int = 0
    cancelled: bool = False


def import_itunes_tracks(store: LibraryStore, itunes_tracks: Sequence, progress: ProgressCb | None = None,
                         should_cancel: Callable[[], bool] | None = None,
                         yield_sec: float = 0.0, source_id: int | None = None) -> ImportResult:
    """Upsert parsed iTunes tracks (see itunes_import.parse_itunes_library) into `store`.
    With `source_id`, every imported track is also listed as belonging to that library
    source (library/sources.py), so the import can be removed again later."""
    result = ImportResult()
    total = len(itunes_tracks)
    pending: list[int] = []
    if progress is not None:
        progress(0, total, "")
    for done, t in enumerate(itunes_tracks, start=1):
        if should_cancel is not None and should_cancel():
            result.cancelled = True
            break
        track_id = store.upsert_track(Track(
            id=None, rel_path=str(t.path), title=t.title, artist=t.artist, album=t.album,
            genre=t.genre, year=t.year, duration_sec=t.duration_sec, bpm=t.bpm,
            rating=t.rating, added_at="", file_format=t.path.suffix.lower().lstrip("."),
            file_added_at=t.date_added,
        ), release_tags=False)   # iTunes has no label / catalog no: keep what a tag scan stored
        if t.date_added:   # iTunes knows when the song was added: it wins over the file date
            store.update_track_fields(track_id, file_added_at=t.date_added)
        result.imported += 1
        pending.append(track_id)
        if progress is not None and (done % 20 == 0 or done == total):
            progress(done, total, t.title)
        if yield_sec and done % 20 == 0:
            time.sleep(yield_sec)
    if source_id is not None:
        store.add_source_tracks(source_id, pending)
    return result


@dataclass
class RekordboxImportResult:
    imported: int = 0
    cancelled: bool = False
    grids: int = 0                # beat grids taken over
    grids_kept: int = 0           # a grid already edited here was kept
    cues: int = 0                 # tracks whose hot cues were taken over
    cues_kept: int = 0            # tracks that already had hot cues here (kept)
    memory_cues: int = 0          # memory cues skipped (no counterpart yet)
    tempo_changes: int = 0        # tracks whose tempo changes (first tempo used)
    playlists: int = 0
    missing: int = 0              # tracks whose file is not on this computer
    unsupported: int = 0
    smart_playlists: int = 0      # Traktor smart lists left out
    app: str = "rekordbox"        # "rekordbox" | "traktor": for the status line


REKORDBOX_PLAYLISTS_META = "rekordbox_playlists:"   # + the xml path -> {playlist name: id}
TRAKTOR_PLAYLISTS_META = "traktor_playlists:"       # + the nml path -> {playlist name: id}


def import_rekordbox_library(store: LibraryStore, library, xml_path: str = "",
                             progress: ProgressCb | None = None,
                             should_cancel: Callable[[], bool] | None = None,
                             yield_sec: float = 0.0, source_id: int | None = None,
                             read_tags: Callable[[Path], Track] | None = None,
                             playlists_meta: str = REKORDBOX_PLAYLISTS_META) -> RekordboxImportResult:
    """Upsert a parsed rekordbox library (rekordbox_import.parse_rekordbox_xml) - or a
    Traktor one (traktor_import.parse_traktor_nml, same shape, `playlists_meta` =
    TRAKTOR_PLAYLISTS_META) - into `store`.

    What is already moum deck's own work stays: a beat grid edited here, hot cues set here
    and a loop saved here are kept; a rating given here is kept. Otherwise rekordbox's value
    is taken (its grid counts as a hand-made grid: analysis keeps it and only fills in the
    "as analysed" copy for GRID RESET, see analysis_pipeline.IMPORTED_GRID_VERSION).
    Playlists made by an earlier import of the same file are refilled, not duplicated."""
    import json

    from .analysis_pipeline import IMPORTED_GRID_VERSION, grid_is_edited
    from .models import BeatGridRecord, CuePointRecord, LoopRecord
    if read_tags is None:
        from .tags import read_tags
    result = RekordboxImportResult(missing=len(library.missing_files), unsupported=library.unsupported,
                                   smart_playlists=getattr(library, "smart_playlists", 0),
                                   app="traktor" if playlists_meta == TRAKTOR_PLAYLISTS_META else "rekordbox")
    fresh_store = store.is_empty()      # nothing to re-read later: the tags are the import's
    tracks = library.tracks
    total = len(tracks)
    ids_by_key: dict[str, int] = {}
    ids_by_location: dict[str, int] = {}
    imported_ids: list[int] = []
    if progress is not None:
        progress(0, total, "")
    for done, rb in enumerate(tracks, start=1):
        if should_cancel is not None and should_cancel():
            result.cancelled = True
            break
        rel = str(rb.path)
        existing = store.get_track_by_path(rel)
        if existing is not None:
            base = existing
        else:
            try:
                base = read_tags(rb.path)
            except Exception:  # noqa: BLE001 - rekordbox's own tags are enough
                base = Track(id=None, rel_path="", title=rb.title, file_format=rb.path.suffix.lower().lstrip("."))
        track = Track(
            id=None, rel_path=rel,
            title=rb.title or base.title, artist=rb.artist or base.artist, album=rb.album or base.album,
            genre=rb.genre or base.genre, year=rb.year or base.year,
            duration_sec=rb.duration_sec or base.duration_sec,
            bpm=rb.bpm if rb.bpm else base.bpm, musical_key=rb.musical_key or base.musical_key,
            rating=rb.rating, comment=rb.comment or base.comment, added_at="",
            file_added_at=rb.date_added or base.file_added_at,
            file_format=base.file_format or rb.path.suffix.lower().lstrip("."),
            bitrate=rb.bitrate or base.bitrate, has_artwork=base.has_artwork,
            track_number=rb.track_number or base.track_number, disc_number=rb.disc_number or base.disc_number,
            album_artist=base.album_artist, label=base.label, catalog_no=base.catalog_no,
        )
        track_id = store.upsert_track(track, release_tags=existing is None)
        if rb.date_added:   # rekordbox knows when the song was added: it wins over the file date
            store.update_track_fields(track_id, file_added_at=rb.date_added)
        if rb.rating and (existing is None or not existing.rating):
            store.update_track_fields(track_id, rating=rb.rating)

        if rb.grid_bpm:
            grid = store.get_beatgrid(track_id)
            if grid_is_edited(grid) and grid.analysis_version != IMPORTED_GRID_VERSION:
                result.grids_kept += 1
            else:
                # stored as "edited" with itself as the analysed copy: analysis then keeps it
                store.set_beatgrid(track_id, BeatGridRecord(
                    bpm=rb.grid_bpm, first_beat_sec=rb.grid_first_beat_sec or 0.0,
                    analysis_version=IMPORTED_GRID_VERSION,
                    analysed_bpm=rb.grid_bpm, analysed_first_beat_sec=rb.grid_first_beat_sec or 0.0))
                if rb.bpm is None or abs(rb.bpm - rb.grid_bpm) > 0.05:
                    store.update_track_fields(track_id, bpm=round(rb.grid_bpm, 2))
                result.grids += 1
        if rb.hot_cues:
            if store.get_cue_points(track_id):
                result.cues_kept += 1
            else:
                store.set_cue_points(track_id, [
                    CuePointRecord(index=c.index, position_sec=c.position_sec,
                                   color=c.color or _HOTCUE_COLORS[(c.index - 1) % len(_HOTCUE_COLORS)],
                                   name=c.name) for c in rb.hot_cues])
                result.cues += 1
        if rb.loop is not None and not store.get_loops(track_id):
            store.set_loops(track_id, [LoopRecord(start_sec=rb.loop[0], end_sec=rb.loop[1])])
        result.memory_cues += rb.memory_cues
        result.tempo_changes += int(rb.tempo_changes)

        if rb.track_id:
            ids_by_key[rb.track_id] = track_id
        ids_by_location[rb.location] = track_id
        imported_ids.append(track_id)
        result.imported += 1
        if progress is not None and (done % 20 == 0 or done == total):
            progress(done, total, rb.title)
        if yield_sec and done % 20 == 0:
            time.sleep(yield_sec)

    if not result.cancelled:
        meta_key = playlists_meta + str(xml_path)
        try:
            known = json.loads(store.get_meta(meta_key, "{}") or "{}")
        except ValueError:
            known = {}
        if not isinstance(known, dict):
            known = {}
        existing_ids = {p.id for p in store.list_playlists()}
        made: dict[str, int] = {}
        for pl in library.playlists:
            table = ids_by_location if pl.key_is_location else ids_by_key
            seen: set[int] = set()
            ids = []
            for key in pl.track_keys:
                tid = table.get(key)
                if tid is not None and tid not in seen:   # a track twice in a list: once here
                    seen.add(tid)
                    ids.append(tid)
            if not ids or pl.name in made:
                continue
            pid = known.get(pl.name)
            if not isinstance(pid, int) or pid not in existing_ids:
                pid = store.create_playlist(pl.name)
            store.set_playlist_tracks(pid, ids)
            made[pl.name] = pid
            result.playlists += 1
        store.set_meta(meta_key, json.dumps(made, ensure_ascii=False))
    if source_id is not None:
        store.add_source_tracks(source_id, imported_ids)
    if fresh_store and not result.cancelled and result.imported:
        from .scanner import mark_tags_current
        mark_tags_current(store)
    return result


# hot cue colours by pad number (audio/deck.py Deck.HOTCUE_COLORS): for cues rekordbox gave none
_HOTCUE_COLORS = ["#ff6a1a", "#2f6bff", "#f2c300", "#e8453c", "#2bb673", "#8a5cf6", "#141312", "#ff9ec2"]


def lower_current_thread_priority() -> None:
    """Best effort: run the calling (background) thread slightly below normal priority so
    the audio callback thread always wins. Only has an effect on Windows; never raises."""
    import sys
    if sys.platform != "win32":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), -1)   # THREAD_PRIORITY_BELOW_NORMAL
    except Exception:  # noqa: BLE001
        pass
