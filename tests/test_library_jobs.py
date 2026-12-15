"""Progress / cancellation of the library scan and the bulk-analysis worker logic, plus the
MainWindow wiring (background thread + gauge) - all headless."""
import time

import numpy as np
import pytest
import soundfile as sf

from moum_deck.library import analysis_pipeline
from moum_deck.library.analysis_pipeline import ANALYSIS_VERSION, AnalysisError, needs_analysis
from moum_deck.library.db import LibraryStore
from moum_deck.library.jobs import AnalysisItem, collect_unanalysed, import_itunes_tracks, run_bulk_analysis
from moum_deck.library.models import BeatGridRecord, Track
from moum_deck.library.scanner import scan_folder


@pytest.fixture
def music_folder(tmp_path):
    root = tmp_path / "music"
    (root / "sub").mkdir(parents=True)
    sr = 8000
    t = np.arange(sr) / sr
    sig = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    for name in ["a.wav", "b.wav", "sub/c.wav"]:
        sf.write(str(root / name), sig, sr)
    (root / "notes.txt").write_text("x")
    return root


def test_analysis_version_is_6():
    assert ANALYSIS_VERSION == 6
    assert needs_analysis(BeatGridRecord(bpm=120.0, first_beat_sec=0.0, analysis_version=5))
    assert not needs_analysis(BeatGridRecord(bpm=120.0, first_beat_sec=0.0, analysis_version=6))
    # a grid edited by hand under an older detector is the user's work: not redone
    assert not needs_analysis(BeatGridRecord(bpm=121.0, first_beat_sec=0.3, analysis_version=5,
                                             analysed_bpm=120.0, analysed_first_beat_sec=0.0))


def test_scan_progress_counts_first_then_reports_each_file(tmp_path, music_folder):
    store = LibraryStore(tmp_path / "lib.db")
    calls = []
    result = scan_folder(store, music_folder, None, progress=lambda d, t, n: calls.append((d, t, n)))
    assert calls[0] == (0, 3, "")
    assert [c[0] for c in calls] == [0, 1, 2, 3]
    assert all(c[1] == 3 for c in calls)
    assert {c[2] for c in calls[1:]} == {"a.wav", "b.wav", "c.wav"}
    assert len(result.added_or_updated) == 3 and not result.cancelled
    # rescan: unchanged files are skipped but still counted in the gauge
    calls.clear()
    result = scan_folder(store, music_folder, None, progress=lambda d, t, n: calls.append((d, t, n)))
    assert result.added_or_updated == [] and calls[-1][:2] == (3, 3)
    store.close()


def test_scan_cancel_stops_early_and_keeps_rows(tmp_path, music_folder):
    store = LibraryStore(tmp_path / "lib.db")
    seen = []

    def progress(d, t, n):
        seen.append(d)

    result = scan_folder(store, music_folder, None, progress=progress,
                         should_cancel=lambda: len(seen) >= 2)   # cancel after the first file
    assert result.cancelled
    assert len(result.added_or_updated) == 1
    assert len(store.search()) == 1
    store.close()


def _items(store, folder, n_tracks=3):
    scan_folder(store, folder, None)
    return [AnalysisItem("local", store, None, t) for t in store.search()]


def test_bulk_analysis_progress_skips_failures_and_updates(tmp_path, music_folder):
    store = LibraryStore(tmp_path / "lib.db")
    items = _items(store, music_folder)
    bad_id = items[1].track.id
    analysed, progress, done_cb = [], [], []

    def fake_analyze(st, root, track):
        if track.id == bad_id:
            raise AnalysisError("boom")
        st.set_beatgrid(track.id, BeatGridRecord(bpm=128.0, first_beat_sec=0.1, analysis_version=ANALYSIS_VERSION))
        track.bpm = 128.0
        analysed.append(track.id)
        return track

    res = run_bulk_analysis(items, progress=lambda d, t, n: progress.append((d, t, n)),
                            on_item_done=lambda it: done_cb.append(it.track.id),
                            pause_sec=0, analyze=fake_analyze)
    assert progress[0] == (0, 3, "") and progress[-1][:2] == (3, 3)
    assert res.analyzed == 2 and len(res.failed) == 1 and not res.cancelled
    assert done_cb == analysed
    # only the failed one still needs analysis
    assert [it.track.id for it in collect_unanalysed(items)] == [bad_id]
    store.close()


def test_bulk_analysis_cancel_and_skip_up_to_date(tmp_path, music_folder):
    store = LibraryStore(tmp_path / "lib.db")
    items = _items(store, music_folder)
    # first item already current -> skipped unless forced
    store.set_beatgrid(items[0].track.id, BeatGridRecord(bpm=100.0, first_beat_sec=0.0, analysis_version=ANALYSIS_VERSION))
    count = []

    def fake_analyze(st, root, track):
        count.append(track.id)
        return track

    res = run_bulk_analysis(items, pause_sec=0, analyze=fake_analyze)
    assert res.skipped_up_to_date == 1 and res.analyzed == 2 and len(count) == 2
    count.clear()
    res = run_bulk_analysis(items, pause_sec=0, analyze=fake_analyze, force=True)
    assert len(count) == 3
    count.clear()
    res = run_bulk_analysis(items, pause_sec=0, analyze=fake_analyze, force=True,
                            should_cancel=lambda: len(count) >= 1)
    assert res.cancelled and len(count) == 1
    store.close()


def test_bulk_analysis_real_pipeline_writes_version_6(tmp_path, music_folder):
    store = LibraryStore(tmp_path / "lib.db")
    items = _items(store, music_folder)[:1]
    res = run_bulk_analysis(items, pause_sec=0)
    assert res.analyzed == 1 and not res.failed
    assert store.get_beatgrid(items[0].track.id).analysis_version == 6
    assert store.get_track(items[0].track.id).bpm
    store.close()


def test_bulk_analysis_missing_file_counts_as_failed(tmp_path):
    store = LibraryStore(tmp_path / "lib.db")
    tid = store.upsert_track(Track(id=None, rel_path=str(tmp_path / "gone.wav"), title="gone", added_at=""))
    item = AnalysisItem("local", store, None, store.get_track(tid))
    res = run_bulk_analysis([item], pause_sec=0)
    assert res.analyzed == 0 and len(res.failed) == 1
    store.close()


def test_itunes_import_progress_and_cancel(tmp_path):
    from pathlib import Path
    from moum_deck.library.itunes_import import ITunesTrack
    store = LibraryStore(tmp_path / "lib.db")
    tracks = [ITunesTrack(Path(f"x{i}.mp3"), f"t{i}", "", "", "", None, 1.0, None, 0) for i in range(45)]
    calls = []
    res = import_itunes_tracks(store, tracks, progress=lambda d, t, n: calls.append(d))
    assert res.imported == 45 and calls[0] == 0 and calls[-1] == 45
    res = import_itunes_tracks(store, tracks, should_cancel=lambda: True)
    assert res.cancelled and res.imported == 0
    store.close()


def test_itunes_reimport_keeps_album_artist_label_catalog_no(tmp_path):
    from pathlib import Path
    from moum_deck.library.itunes_import import ITunesTrack
    store = LibraryStore(tmp_path / "lib.db")
    p = Path("x.mp3")
    tid = store.upsert_track(Track(id=None, rel_path=str(p), title="old", added_at="",
                                   album_artist="AA", label="Lbl", catalog_no="CAT-1"))
    import_itunes_tracks(store, [ITunesTrack(p, "new", "", "", "", None, 1.0, None, 0)])
    t = store.get_track(tid)
    assert t.title == "new"
    assert (t.album_artist, t.label, t.catalog_no) == ("AA", "Lbl", "CAT-1")
    store.close()


def _wait(qapp, cond, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_main_window_scan_runs_in_background_and_shows_gauge(tmp_path, music_folder):
    from PySide6.QtWidgets import QApplication
    from moum_deck.ui.main_window import MainWindow
    qapp = QApplication.instance() or QApplication([])
    w = MainWindow()
    try:
        w._on_scan_folder(str(music_folder))
        assert w._job_kind == "scan"                       # returned immediately, work is in the background
        assert not w.library_widget.progress_row.isHidden()
        assert _wait(qapp, lambda: w._job_kind is None)
        assert w.library_widget.progress_row.isHidden()
        assert len(w.library_widget.model.tracks) == 3

        # bulk analysis of everything (version 0 rows) then nothing left to do
        w._on_analyze_all()
        assert w._job_kind == "analyze"
        w._on_analyze_all()                                # second request while busy is refused
        assert _wait(qapp, lambda: w._job_kind is None, timeout=60)
        store = w.library.stores["local"][0]
        assert all(not needs_analysis(store.get_beatgrid(t.id)) for t in store.search())
        assert all(t.bpm for t in w.library_widget.model.tracks)
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()
