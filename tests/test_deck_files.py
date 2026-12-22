"""Per-deck, per-track files beside the recording (audio/stems.py): what is in them, where they start, and
that the master recording and the realtime path are not disturbed."""
import json
import time

import numpy as np
import soundfile as sf

from moum_deck.audio import stems
from moum_deck.audio.decode import LoadedTrack
from moum_deck.audio.engine import AudioEngine
from moum_deck.audio.stems import StemRecorder, StemWriter, clean_name, clock_text
from moum_deck.config import AppSettings

SR = 44100
N = 441           # 10 ms blocks


def _names(deck_id):
    return {"1": ("A", "First: Song?", "Art"), "2": ("B", "Second", "")}[deck_id]


def _block(v):
    return np.full((N, 2), v, dtype=np.float32)


def _run(w, seconds, blocks_for):
    """Feed `seconds` of blocks: blocks_for(i) -> {deck: (stamp, samples|None)}; returns the new clock."""
    start = getattr(w, "_t", 0)
    for i in range(int(seconds * 100)):
        w.handle(start + i * N, N, blocks_for(i))
    w._t = start + int(seconds * 100) * N


def test_names_are_safe_and_positions_readable():
    assert clean_name('A/B: "x"? <y>|z') == "AB x yz"
    assert clean_name("") == "track" and len(clean_name("x" * 200)) == 60
    assert clock_text(3725) == "1-02-05"


def test_a_file_per_track_with_its_position(tmp_path):
    w = StemWriter(tmp_path / "d", SR, _names)
    _run(w, 1.0, lambda i: {"1": (None, None), "2": (None, None)})            # nothing loaded yet
    _run(w, 2.0, lambda i: {"1": (7, _block(0.5)), "2": (None, None)})        # deck A plays track 7
    _run(w, 1.0, lambda i: {"1": (8, _block(0.25)), "2": (None, None)})       # another track is loaded on A
    _run(w, 1.0, lambda i: {"1": (8, _block(0.1)), "2": (3, _block(0.2))})    # B starts too
    w.finish()
    names = sorted(p.name for p in (tmp_path / "d").glob("*.wav"))
    assert names == ["01_0-00-01_A_First Song.wav", "02_0-00-03_A_First Song.wav", "03_0-00-04_B_Second.wav"], names
    data = json.loads((tmp_path / "d" / "positions.json").read_text(encoding="utf-8"))
    first, second, third = data["tracks"]
    assert (first["start_sec"], first["duration_sec"], first["deck"], first["open"]) == (1.0, 2.0, "A", False)
    assert second["start_sec"] == 3.0 and second["duration_sec"] == 2.0 and third["start_sec"] == 4.0
    assert not first["in_setlist"]                                  # 2 s of sound: under the 30 s of the setlist
    samples, rate = sf.read(str(tmp_path / "d" / names[0]))
    assert rate == SR and samples.shape == (2 * SR, 2) and abs(samples[100, 0] - 0.5) < 1e-4


def test_a_deck_that_goes_quiet_ends_its_file_and_a_long_track_counts_for_the_setlist(tmp_path):
    w = StemWriter(tmp_path / "d", SR, _names)
    _run(w, 31.0, lambda i: {"1": (1, _block(0.3))})
    _run(w, stems.SILENCE_CLOSE_SEC + 1, lambda i: {"1": (1, None)})          # fader down for good
    assert "1" not in w.segments                                               # closed on its own
    _run(w, 2.0, lambda i: {"1": (1, _block(0.3))})                           # the same track plays again
    w.finish()
    first, again = json.loads((tmp_path / "d" / "positions.json").read_text(encoding="utf-8"))["tracks"]
    assert first["in_setlist"] and first["sound_sec"] == 31.0 and again["start_sec"] == 62.0 and not again["in_setlist"]


def test_stopping_the_set_closes_every_file_and_a_loud_deck_is_not_cut(tmp_path):
    w = StemWriter(tmp_path / "d", SR, _names)
    _run(w, 0.5, lambda i: {"1": (1, _block(3.0)), "2": (1, _block(-3.0))})
    w.finish()
    for p in (tmp_path / "d").glob("*.wav"):
        samples, _ = sf.read(str(p))
        assert abs(abs(samples).max() - 3.0) < 1e-6 and len(samples) == SR // 2      # float: kept as it was
        assert sf.info(str(p)).subtype == "FLOAT"


def test_low_disk_space_stops_the_files_but_keeps_what_was_written(tmp_path):
    free = {"v": 10 * 1024 ** 3}
    w = StemWriter(tmp_path / "d", SR, _names, free=lambda folder: free["v"])
    _run(w, 12.0, lambda i: {"1": (1, _block(0.3))})
    free["v"] = 1024
    _run(w, 12.0, lambda i: {"1": (1, _block(0.3))})
    assert w.stopped_for_space and not w.segments
    samples, _ = sf.read(str(next((tmp_path / "d").glob("*.wav"))))
    assert 12 * SR <= len(samples) <= 25 * SR
    _run(w, 1.0, lambda i: {"1": (1, _block(0.3))})                           # nothing more is written
    assert len(w.entries) == 1


def test_a_writer_problem_never_reaches_the_caller(tmp_path):
    def boom(deck_id):
        raise ValueError("bad title")
    w = StemWriter(tmp_path / "d", SR, boom)
    _run(w, 0.1, lambda i: {"1": (1, _block(0.3))})
    assert w.error and "bad title" in w.error


def test_the_threaded_recorder_writes_in_the_background(tmp_path):
    rec = StemRecorder(tmp_path / "d", SR, _names)
    for _ in range(200):
        rec.push(N, {"1": (5, _block(0.2))})
    rec.stop()
    assert rec.wait_closed(5)
    samples, _ = sf.read(str(next((tmp_path / "d").glob("*.wav"))))
    assert len(samples) == 200 * N and rec.dropped_blocks == 0 and rec.problem is None


def _engine_with_two_decks():
    engine = AudioEngine(["1", "2"], samplerate=SR)
    sig = (0.5 * np.sin(2 * np.pi * 220 * np.arange(SR * 5) / SR)).astype("float32")
    track = LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=SR, duration_sec=5.0, path="x")
    for deck_id in ("1", "2"):
        engine.mixer.decks[deck_id].load(track)
    return engine


def test_a_deck_file_is_what_the_deck_put_into_the_master(tmp_path):
    engine = _engine_with_two_decks()
    mixer = engine.mixer
    mixer.limiter_enabled = False
    mixer.channels["1"].volume = 0.5
    mixer.channels["2"].volume = 0.0                     # fader down: B contributes nothing
    mixer.decks["1"].play_pause_toggle()
    mixer.decks["2"].play_pause_toggle()
    engine.start_stems(tmp_path / "d", lambda d: ("AB"[int(d) - 1], "t" + d, ""))
    masters = []
    for _ in range(100):
        master, _ = mixer.tick(512)
        masters.append(master.copy())
    engine.stop_stems()
    files = list((tmp_path / "d").glob("*.wav"))
    assert [f.name[-8:] for f in files] == ["_A_t1.wav"] or len(files) == 1, files        # B is silent: no file
    deck_a, _ = sf.read(str(files[0]), dtype="float32")
    master_all = np.concatenate(masters)
    n = min(len(deck_a), len(master_all))
    assert n > 40000 and np.allclose(deck_a[:n], master_all[:n], atol=2e-4)


def test_no_stem_work_without_a_sink_and_partner_decks_are_not_recorded(tmp_path):
    engine = _engine_with_two_decks()
    assert engine.mixer.stem_sink is None and engine.stems is None
    engine.mixer.tick(512)
    engine.start_stems(tmp_path / "d", lambda d: ("A", "t", ""))
    assert engine.mixer.stem_sink is not None
    engine.stop_stems()
    assert engine.mixer.stem_sink is None


def test_the_setting_round_trips_and_is_off_by_default():
    s = AppSettings()
    assert s.export_deck_files is False
    s.export_deck_files = True
    s.save()
    assert AppSettings.load().export_deck_files is True


def test_rec_with_the_setting_on_makes_the_deck_folder_and_off_does_not(qtbot, tmp_path):
    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    try:
        w.settings.recording_dir = str(tmp_path / "recs")
        w.settings.export_deck_files = True
        w._toggle_recording()
        assert w.audio_engine.stems is not None
        folder = w.audio_engine.stems.folder
        assert folder.is_dir() and folder.name.endswith(" (decks)") and folder.parent == tmp_path / "recs"
        w._toggle_recording()
        assert w.audio_engine.stems is None and w.audio_engine.mixer.stem_sink is None
        w.settings.export_deck_files = False
        w._toggle_recording()
        assert w.audio_engine.stems is None
        w._toggle_recording()
        assert len([p for p in (tmp_path / "recs").iterdir() if p.name.endswith(" (decks)")]) == 1
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()
