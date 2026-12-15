"""Decode -> analyze (BPM/grid/key/waveform) -> persist, run off the audio thread so a
deck already playing never glitches while another track loads/analyzes (F-20).

Call `analyze_and_store(store, store_root, track)` from a background thread (the UI
layer owns the thread pool / QThread choice - kept out of this module so it stays
testable without Qt).
"""
from __future__ import annotations

from pathlib import Path

from ..audio import analysis as analysis_mod
from ..audio.decode import DecodeError, LoadedTrack, UnsupportedFormatError, load_audio
from .db import LibraryStore
from .models import BeatGridRecord, Track

WAVEFORM_BUCKET_SIZE = analysis_mod.WAVEFORM_BUCKET
# Bump when BPM / grid detection changes enough that stored results should be redone.
# 2 = comb-filter tempo + octave folding + fine refinement (fixed half-tempo results
#     and ~4 BPM quantisation of version 1).
# 3 = band-filtered, 3 ms waveform (was 512-sample FFT buckets) - redo so existing
#     tracks get the detailed waveform too.
# 4 = tempo refined by beat-phase drift across the track (synced decks drifted apart)
# 5 = improved BPM / beat-grid detector (audio/analysis.py) - everything is redone.
ANALYSIS_VERSION = 5
# analysis_version of a grid taken over from another DJ app (rekordbox import): stored as a
# hand-edited grid (the analysis keeps it), but the track still needs one analysis run here
# for its waveform (and its key when the import had none).
IMPORTED_GRID_VERSION = 0


def grid_is_edited(grid: BeatGridRecord | None) -> bool:
    """The stored grid was hand-edited (the analysed one is kept next to it for GRID RESET)."""
    return grid is not None and grid.analysed_bpm is not None


def needs_analysis(grid: BeatGridRecord | None) -> bool:
    """Never analysed, or analysed by an older detector. A hand-edited grid is the user's
    work: it counts as up to date whatever detector version produced the original."""
    if grid is None:
        return True
    if grid_is_edited(grid):
        return grid.analysis_version == IMPORTED_GRID_VERSION
    return grid.analysis_version < ANALYSIS_VERSION


class AnalysisError(Exception):
    pass


def analyze_and_store(store: LibraryStore, store_root: Path | None, track: Track,
                       loaded: LoadedTrack | None = None, keep_edited_grid: bool = True) -> Track:
    """Decode the track, run BPM/key/waveform analysis, and persist results. Returns
    the updated Track. Raises AnalysisError on unreadable/unsupported files (caller
    decides how to surface that - see error handling requirements: notify, don't crash,
    and treat the file as unavailable rather than aborting anything else).

    A hand-edited beat grid is kept (only the "as analysed" copy used by GRID RESET is
    refreshed) unless `keep_edited_grid=False` - the explicit "re-analyse the grid" action.

    `store_root=None` matches the local store convention (see library/manager.py):
    `track.rel_path` is already an absolute path in that case.

    Pass `loaded` when the caller already decoded this file (e.g. main_window.py's
    track-load path also needs the decoded audio to actually play it) so the file isn't
    decoded twice in a row - full mp3/m4a decode shells out to ffmpeg and is not free."""
    from .paths import track_file_path
    abs_path = track_file_path(store_root, track.rel_path)
    if loaded is None:
        try:
            loaded = load_audio(abs_path)
        except (DecodeError, UnsupportedFormatError, FileNotFoundError) as exc:
            raise AnalysisError(f"{abs_path.name}: {exc}") from exc

    grid = analysis_mod.detect_bpm_and_grid(loaded.samples, loaded.samplerate)
    key = analysis_mod.detect_key(loaded.samples, loaded.samplerate)
    waveform = analysis_mod.compute_waveform(loaded.samples, loaded.samplerate, bucket_size=WAVEFORM_BUCKET_SIZE)

    existing = store.get_beatgrid(track.id)
    imported = grid_is_edited(existing) and existing.analysis_version == IMPORTED_GRID_VERSION
    key_code = key.camelot
    if imported:   # the key the other app gave stays (it may be the user's own correction)
        stored = store.get_track(track.id)
        if stored is not None and stored.musical_key:
            key_code = stored.musical_key
    if keep_edited_grid and grid_is_edited(existing):
        # the user's grid edits stay: only the "as analysed" copy (GRID RESET) is refreshed
        store.set_beatgrid(track.id, BeatGridRecord(
            bpm=existing.bpm, first_beat_sec=existing.first_beat_sec, analysis_version=ANALYSIS_VERSION,
            analysed_bpm=grid.bpm, analysed_first_beat_sec=grid.first_beat_sec))
        shown_bpm = existing.bpm
    else:
        store.set_beatgrid(track.id, BeatGridRecord(bpm=grid.bpm, first_beat_sec=grid.first_beat_sec,
                                                    analysis_version=ANALYSIS_VERSION))
        shown_bpm = grid.bpm
    store.set_waveform(track.id, waveform.bucket_size, waveform.samplerate, waveform.peaks.tobytes())
    store.update_track_fields(track.id, bpm=shown_bpm, musical_key=key_code, duration_sec=loaded.duration_sec)

    track.bpm = shown_bpm
    track.musical_key = key_code
    track.duration_sec = loaded.duration_sec
    return track
