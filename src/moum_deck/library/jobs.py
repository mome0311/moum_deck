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

from .analysis_pipeline import ANALYSIS_VERSION, AnalysisError, analyze_and_store, needs_analysis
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
    """Items whose stored beat grid is missing or from an older detector version."""
    states: dict[int, dict] = {}       # one beat-grid query per store, not one per track
    out = []
    for it in items:
        table = states.get(id(it.store))
        if table is None:
            table = states[id(it.store)] = it.store.beatgrid_states()
        state = table.get(it.track.id)
        if state is None or (not state[1] and state[0] < ANALYSIS_VERSION):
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
