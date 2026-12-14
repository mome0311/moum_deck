"""Regression tests for the audio-side robustness audit: audio-callback safety against
other threads, lost seeks, half-time sync, key-lock position, WSOLA priming, and a
number of smaller state / DSP fixes."""
import threading
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from moum_deck.audio import stretch
from moum_deck.audio.analysis import BeatGrid
from moum_deck.audio.deck import Deck, LoopRegion
from moum_deck.audio.decode import LoadedTrack, load_audio
from moum_deck.audio.dsp import BiquadStereo, SweepFilter, ThreeBandEQ
from moum_deck.audio.engine import AudioEngine, Mixer, OutputDeviceConfig, RingBuffer
from moum_deck.audio.recorder import Recorder
from moum_deck.audio.stretch import VariableRateReader

SR = 44100


def _track(seconds=20.0, freq=220.0, amp=0.5, noise=0.0, seed=0) -> LoadedTrack:
    t = np.arange(int(SR * seconds)) / SR
    x = amp * np.sin(2 * np.pi * freq * t)
    if noise:
        x = x + noise * np.random.default_rng(seed).standard_normal(len(t))
    x = x.astype(np.float32)
    return LoadedTrack(samples=np.column_stack([x, x]), samplerate=SR,
                       duration_sec=seconds, path=Path("synthetic.wav"))


def _grid(bpm=120.0, first=0.0) -> BeatGrid:
    return BeatGrid(bpm=bpm, first_beat_sec=first, beat_period_sec=60.0 / bpm)


def _deck(bpm=120.0, first=0.0, **kw) -> Deck:
    d = Deck("1")
    d.load(_track(**kw), beat_grid=_grid(bpm, first))
    return d


# ---- 1: the audio callback must survive other threads --------------------------------
def test_callback_error_gives_silence_and_keeps_the_stream_alive(monkeypatch):
    engine = AudioEngine(["1", "2"])
    cfg = OutputDeviceConfig(controller_id="c", device_name_or_index=0, is_master_output=True)
    callback = engine._make_primary_callback(cfg, 4)
    real_tick = engine.mixer.tick
    calls = {"n": 0}

    def flaky_tick(frames):
        calls["n"] += 1
        if calls["n"] == 1:
            raise AttributeError("'NoneType' object has no attribute 'end_sec'")
        return real_tick(frames)

    monkeypatch.setattr(engine.mixer, "tick", flaky_tick)
    out = np.ones((128, 4), dtype=np.float32)
    callback(out, 128, None, None)            # must not raise
    assert np.all(out == 0) and engine.callback_errors == 1
    assert engine.last_callback_error == "AttributeError: 'NoneType' object has no attribute 'end_sec'"
    callback(out, 128, None, None)            # and the next block works again
    assert engine.callback_errors == 1


def test_loop_cleared_mid_render_does_not_crash():
    """The old code read self.loop several times per block; another thread clearing it in
    between raised AttributeError in the audio callback."""
    class FlakyDeck(Deck):
        reads = 0
        _real = None

        @property
        def loop(self):
            FlakyDeck.reads += 1
            return self._real if FlakyDeck.reads == 1 else None

        @loop.setter
        def loop(self, value):
            self._real = value

    for keylock in (False, True):
        d = FlakyDeck("1")
        d.load(_track(), beat_grid=_grid())
        d.set_keylock(keylock)
        d.loop = LoopRegion(1.0, 2.0)
        d.loop_active = True
        d._seek_sec(1.5)
        d.play()
        FlakyDeck.reads = 0
        d.render(512)                           # must not raise


def test_render_races_with_load_unload_and_loop_edits():
    d = _deck()
    d.loop = LoopRegion(1.0, 1.5)
    d.loop_active = True
    d.play()
    errors = []
    stop = threading.Event()

    def audio():
        while not stop.is_set():
            try:
                d.render(256)
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))
                return

    t = threading.Thread(target=audio)
    t.start()
    track = _track(seconds=5.0)
    deadline = time.monotonic() + 0.8
    i = 0
    while time.monotonic() < deadline:
        i += 1
        d.load(track, beat_grid=_grid(), loop=LoopRegion(0.5, 1.0))
        d.loop_active = True
        d.play()
        d.loop = None
        d.unload() if i % 3 == 0 else None
        d.loop_halve()
    stop.set()
    t.join()
    assert errors == []


def test_cue_bus_added_while_ticking_does_not_break_the_tick():
    m = Mixer(["1", "2"])
    m.decks["1"].load(_track(seconds=2.0), beat_grid=_grid())
    m.decks["1"].play()
    errors = []
    stop = threading.Event()

    def audio():
        while not stop.is_set():
            try:
                m.tick(128)
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))
                return

    t = threading.Thread(target=audio)
    t.start()
    for i in range(400):
        m.add_cue_bus(f"c{i}")
    stop.set()
    t.join()
    assert errors == []


# ---- 3: a seek made while a read is running is not overwritten -----------------------
def test_seek_during_a_direct_read_is_not_lost(monkeypatch):
    r = VariableRateReader(_track().samples, SR)
    real = stretch._sinc_read

    def seeking_read(source, positions, rate):
        r.seek(30000)                           # "HID thread" seeks mid-read
        return real(source, positions, rate)

    monkeypatch.setattr(stretch, "_sinc_read", seeking_read)
    r.seek(1000.5)
    r.set_rate(1.01)
    r.read_direct(256)
    assert r.position == 30000
    r.read_ramp(1.0, 1.2, 256)
    assert r.position == 30000


def test_seek_during_a_wsola_read_is_not_lost(monkeypatch):
    r = VariableRateReader(_track().samples, SR)
    r.set_keylock(True)
    r.set_rate(1.04)
    real = r._next_wsola_hop
    done = {"seeked": False}

    def seeking_hop(position):
        if not done["seeked"]:
            done["seeked"] = True
            r.seek(40000)
        return real(position)

    monkeypatch.setattr(r, "_next_wsola_hop", seeking_hop)
    r.read(512)
    assert r.position == 40000
    out = r.read(512)                           # and playback goes on from there, reset cleanly
    assert np.isfinite(out).all()
    assert abs(r.audible_position - (40000 + 512 * 1.04)) < 2 * r.hop_out * 1.04


# ---- 2 / 16: half / double time sync -------------------------------------------------
def test_half_time_sync_settles_without_resyncing_every_block():
    m = Mixer(["1", "2"])
    master, slave = m.decks["1"], m.decks["2"]
    master.load(_track(seconds=40.0), beat_grid=_grid(140.0))
    slave.load(_track(seconds=40.0), beat_grid=_grid(70.0, first=0.1))
    master.play()
    slave.play()
    calls = {"n": 0}
    real = slave.sync_to_bpm

    def counting(*a, **k):
        calls["n"] += 1
        return real(*a, **k)

    assert m.sync_deck("2")
    assert slave.sync_octave == 0.5
    slave.sync_to_bpm = counting
    for _ in range(int(6 * SR / 256)):
        m.tick(256)
    assert calls["n"] == 0                      # no per-block re-sync
    assert slave.synced
    err = slave.sync_phase_error(master.beat_fraction())
    assert abs(err) < 0.03
    assert abs(slave._sync_bend - 1.0) < 0.005  # the phase lock is not fighting a permanent error


def test_double_time_sync_keeps_phase():
    m = Mixer(["1", "2"])
    master, slave = m.decks["1"], m.decks["2"]
    master.load(_track(seconds=40.0), beat_grid=_grid(70.0))
    slave.load(_track(seconds=40.0), beat_grid=_grid(140.0, first=0.05))
    master.play()
    slave.play()
    assert m.sync_deck("2")
    assert slave.sync_octave == 2.0
    for _ in range(int(6 * SR / 256)):
        m.tick(256)
    assert abs(slave.sync_phase_error(master.beat_fraction())) < 0.03


def test_sync_button_takes_the_shortest_phase_difference():
    d = _deck(120.0)                            # 0.5 s beats
    d._seek_sec(10.45)                          # 0.9 of a beat
    d.sync_to_bpm(120.0, target_phase_sec=0.05, target_period_sec=0.5)   # master is at 0.1
    assert d.position_sec == pytest.approx(10.5 + 0.05, abs=1e-3)       # +0.2 beat, not -0.8


# ---- 5: audible position under key lock --------------------------------------------
def test_keylock_audible_position_advances_smoothly():
    r = VariableRateReader(_track(seconds=30.0).samples, SR)
    r.set_keylock(True)
    r.set_rate(1.05)
    r.seek(20000)
    heard = []
    for _ in range(60):
        r.read(512)
        heard.append(r.audible_position)
    steps = np.diff(heard)
    assert np.all(np.abs(steps - 512 * 1.05) < 1.0)        # no per-block sawtooth
    assert r.position - r.audible_position >= 0


def test_deck_phase_uses_the_audible_position():
    d = _deck()
    d.set_keylock(True)
    d.set_tempo_percent(0.5)
    d._seek_sec(5.0)
    d.play()
    for _ in range(10):
        d.render(512)
    assert d.position_sec * SR == pytest.approx(d.reader.audible_position)
    assert d.reader.position - d.reader.audible_position > 0 or d.reader._fifo.shape[0] == 0


# ---- 6: no fade-in after a seek under key lock --------------------------------------
def test_keylock_seek_has_no_fade_in():
    r = VariableRateReader(_track(seconds=30.0, amp=0.5).samples, SR)
    r.set_keylock(True)
    r.set_rate(1.02)
    for _ in range(10):
        r.read(512)
    r.seek(400000)
    first = r.read(512)[:, 0]
    source_rms = 0.5 / np.sqrt(2)
    rms_start = np.sqrt(np.mean(first[:256] ** 2))
    assert rms_start > 0.8 * source_rms         # was ~0.2 (rising half of a Hann window)


# ---- 7: beat jump keeps the beat phase ------------------------------------------------
def test_beatjump_keeps_sub_beat_phase_with_quantize_on():
    d = _deck(120.0)
    d.set_quantize(True)
    d._seek_sec(10.15)                          # 0.3 beat into a beat
    d.beatjump(4)
    assert d.position_sec == pytest.approx(10.15 + 2.0, abs=1e-3)
    d.beatjump(-1)
    assert d.position_sec == pytest.approx(10.15 + 1.5, abs=1e-3)


# ---- 10: a stopped deck's meter falls --------------------------------------------------
def test_meter_decays_while_paused():
    d = _deck()
    d.play()
    for _ in range(10):
        d.render(512)
    loud = d.meter.peak_db
    assert loud > -20
    d.pause()
    for _ in range(120):                         # ~1.4 s at 12 dB/s
        d.render(512)
    assert d.meter.peak_db < loud - 10


# ---- 12: recorder clips ----------------------------------------------------------------
def test_recorder_clips_instead_of_wrapping(tmp_path):
    path = tmp_path / "hot.wav"
    rec = Recorder()
    rec.start(path, samplerate=SR)
    rec.push(np.full((512, 2), 1.5, dtype=np.float32))
    rec.push(np.full((512, 2), -2.0, dtype=np.float32))
    rec.stop()
    data, _ = sf.read(str(path))
    assert np.all(data[:512] > 0.99) and np.all(data[512:] < -0.99)


# ---- 9: ring buffer ----------------------------------------------------------------------
def test_ring_buffer_wraps_and_keeps_order():
    ring = RingBuffer(capacity_frames=100)
    seq = np.arange(1000, dtype=np.float32)
    got = []
    for i in range(0, 1000, 30):
        chunk = seq[i:i + 30]
        ring.write(np.column_stack([chunk, chunk]))
        got.append(ring.read(30)[:, 0])
    heard = np.concatenate(got)
    assert np.array_equal(heard[:1000], seq)     # (the last read is padded with silence)


def test_ring_buffer_overflow_drops_oldest_and_pads_underrun():
    ring = RingBuffer(capacity_frames=64)
    ring.write(np.column_stack([np.arange(100.0)] * 2).astype(np.float32))
    out = ring.read(64)
    assert out[0, 0] == 36 and out[-1, 0] == 99
    assert np.all(ring.read(8) == 0)


def test_ring_buffer_drops_accumulated_latency():
    ring = RingBuffer(capacity_frames=44100, target_frames=1024)
    for _ in range(80):                          # 80 blocks piled up before the consumer started
        ring.write(np.ones((512, 2), dtype=np.float32))
    ring.read(512)
    assert ring.level_frames() <= 1024 + 512
    ring.clear()
    assert ring.level_frames() == 0


# ---- 15 / 22: cue previews and per-track state ------------------------------------------
def test_cue_press_clears_a_stale_hot_cue_preview():
    d = _deck()
    d.set_quantize(False)
    d._seek_sec(2.0)
    d.set_hot_cue(1)
    d._seek_sec(0.5)
    d.trigger_hot_cue(1)                        # stopped: previews while the pad is held
    assert d._hotcue_preview == 1
    d.cue_button_press()                        # CUE during the preview
    assert d._hotcue_preview is None
    pos = d.position_sec
    d.hot_cue_release(1)                        # releasing the pad afterwards does nothing
    assert d.position_sec == pytest.approx(pos, abs=0.01)


def test_hot_cue_and_cue_previews_are_mutually_exclusive():
    d = _deck()
    d.set_quantize(False)
    d.set_hot_cue(1)
    d._seek_sec(1.0)
    d.cue_button_press()
    assert d._cue_preview
    d.trigger_hot_cue(1)
    assert d._hotcue_preview == 1 and not d._cue_preview


def test_stale_preview_flag_does_not_swallow_play():
    d = _deck()
    d._hotcue_preview = 3                       # left behind (pad held while the mode switched)
    d.play_pause_toggle()
    assert d.playing and d._hotcue_preview is None


def test_load_resets_transient_state():
    d = _deck()
    d._cue_preview = True
    d._hotcue_preview = 2
    d._nudge_until = 1e12
    d._bend = 0.05
    d._auto_scratch = True
    d._scratch_rate = 3.0
    d.scratching = True
    d.grid_edit = True
    d.set_keylock(True)
    d.load(_track(), beat_grid=_grid())
    assert not d._cue_preview and d._hotcue_preview is None
    assert d._nudge_until == 0 and d._bend == 0
    assert not d._auto_scratch and d._scratch_rate == 0 and not d.scratching
    assert not d.grid_edit
    assert d.reader.keylock                     # key lock carries over on purpose


# ---- 17: effects start clean -----------------------------------------------------------------
def test_effect_does_not_replay_stale_audio_when_re_engaged():
    m = Mixer(["1", "2"])
    deck = m.decks["1"]
    deck.load(_track(seconds=20.0, noise=0.2), beat_grid=_grid())
    deck.play()
    m.fx.selected = 0                           # echo
    deck.filter.position = 0.9
    deck.filter.update()
    for _ in range(int(2 * SR / 512)):
        m.tick(512)                             # fills the echo line
    deck.pause()
    deck.filter.position = 0.0                  # dry: the effect is no longer fed
    deck.filter.update()
    for _ in range(4):
        m.tick(512)
    deck.filter.position = 0.9                  # engaged again
    deck.filter.update()
    for _ in range(6):                          # ~70 ms, well inside the 0.375 s echo delay
        master, _ = m.tick(512)
        assert np.max(np.abs(master)) < 1e-6


# ---- 18: sweep filter switching -----------------------------------------------------------------
def test_sweep_filter_starts_from_clean_state_when_switched_in():
    sig = np.full((512, 2), 0.7)
    fresh = SweepFilter(samplerate=SR)
    fresh.position = 0.8
    fresh.update()
    expected = fresh.process(sig)

    f = SweepFilter(samplerate=SR)
    f.position = 0.8
    f.update()
    for _ in range(3):
        f.process(sig)                          # leave state behind
    f.position = 0.0
    f.update()
    f.process(sig)                              # bypassed
    f.position = 0.8
    f.update()
    assert np.allclose(f.process(sig), expected)

    f.position = -0.8                           # HP -> LP flip: also starts clean
    f.update()
    lp = SweepFilter(samplerate=SR)
    lp.position = -0.8
    lp.update()
    assert np.allclose(f.process(sig), lp.process(sig))


def test_biquad_swaps_coefficients_as_one_pair():
    q = BiquadStereo()
    q.set_coeffs((0.5, 0.1, 0.0, 0.2, 0.0))
    b, a = q._ba
    assert list(b) == [0.5, 0.1, 0.0] and list(a) == [1.0, 0.2, 0.0]


def test_flat_eq_is_bypassed_and_reengages_without_click():
    eq = ThreeBandEQ(samplerate=SR)
    eq.update()
    sig = (0.3 * np.sin(2 * np.pi * 100 * np.arange(512) / SR))[:, None] * np.ones((1, 2))
    for _ in range(8):
        out = eq.process(sig)
    assert np.allclose(out, sig)
    eq.low_gain = -1.0
    eq.update()
    cont = np.concatenate([eq.process(np.roll(sig, 0, axis=0)) for _ in range(2)])
    assert np.max(np.abs(np.diff(cont[:, 0]))) < 0.3          # no step at the re-engagement


# ---- 24: decode sanitising ----------------------------------------------------------------------------
def test_decode_replaces_nan_and_inf(tmp_path):
    x = np.full((2048, 2), 0.1, dtype=np.float32)
    x[100, 0] = np.nan
    x[200, 1] = np.inf
    path = tmp_path / "bad.wav"
    sf.write(str(path), x, SR, subtype="FLOAT")
    track = load_audio(path)
    assert np.isfinite(track.samples).all()


# ---- 25: loop limits -----------------------------------------------------------------------------------
def test_loop_halve_and_double_are_bounded():
    d = _deck(120.0, seconds=10.0)
    d._seek_sec(2.0)
    d.set_loop_beats(4)
    for _ in range(30):
        d.loop_halve()
    length = d.loop.end_sec - d.loop.start_sec
    assert length == pytest.approx(0.5 / 32, rel=1e-6)
    for _ in range(30):
        d.loop_double()
    assert d.loop.end_sec <= d.duration_sec + 1e-9
    d.play()
    for _ in range(4):
        d.render(512)                            # a clamped loop renders fine


# ---- 26: recording survives reconfiguring the outputs ------------------------------------------------
def test_recording_continues_across_configure_outputs(tmp_path):
    engine = AudioEngine(["1", "2"])
    engine.start_recording(tmp_path / "set.wav")
    engine.configure_outputs([])
    assert engine.recorder.is_recording
    engine.on_master_block(np.zeros((512, 2), dtype=np.float32))
    assert engine.stop_recording() == tmp_path / "set.wav"
    engine.start_recording(tmp_path / "again.wav")
    engine.close()                               # a real shutdown still ends it
    assert not engine.recorder.is_recording


# ---- 27: jog speed estimate ------------------------------------------------------------------------------
def test_jog_bend_handles_fast_report_rates(monkeypatch):
    d = _deck()
    clock = {"t": 100.0}
    monkeypatch.setattr("moum_deck.audio.deck.time.monotonic", lambda: clock["t"])
    for _ in range(40):                          # 500 Hz reports, 4 ms of audio each
        clock["t"] += 0.002
        d.jog_bend(0.004)                        # 2 s/s
    assert d._bend > 0.07                        # the old 4 ms floor read this as 1 s/s -> 0.04


# ---- 21: search on a playing deck ----------------------------------------------------------------------------
def test_search_on_a_playing_deck_does_not_stop_it_first():
    d = _deck()
    d._seek_sec(5.0)
    d.play()
    d.render(512)
    before = d.reader.position
    d.search(0.0005)                             # first touch of a SHIFT+jog search
    d.render(512)
    assert d.reader.position - before > 0.9 * 512


# ---- 29 / 30: faster kernels stay accurate ----------------------------------------------------------------------
def test_polyphase_sinc_matches_direct_evaluation():
    rng = np.random.default_rng(1)
    src = rng.standard_normal((4000, 2)).astype(np.float32) * 0.3
    pos = rng.uniform(100, 3800, 500)
    for rate in (0.9, 1.0, 1.37, 3.0):
        got = stretch._sinc_read(src, pos, rate)
        cutoff = min(1.0, 1.0 / rate)
        k = np.arange(-7, 9)
        idx0 = np.floor(pos).astype(int)
        x = k[None, :] - (pos - idx0)[:, None]
        ker = np.sinc(x * round(cutoff * 100) / 100)
        u = np.clip(x / 8, -1, 1)
        ker *= 0.42 + 0.5 * np.cos(np.pi * u) + 0.08 * np.cos(2 * np.pi * u)
        ker /= ker.sum(axis=1, keepdims=True)
        want = np.einsum("ft,ftc->fc", ker, src[idx0[:, None] + k[None, :]])
        assert np.max(np.abs(got - want)) < 2e-4


def test_best_match_offset_is_the_true_maximum():
    r = VariableRateReader(_track(seconds=6.0, noise=0.3).samples, SR)
    r.set_keylock(True)
    r.set_rate(1.03)
    r.read(2048)
    start = int(round(r.position)) - r.search_radius
    region = r.source[max(0, start):start + r.frame_size + 2 * r.search_radius]
    got = r._best_match_offset(region)
    overlap = r.frame_size - r.hop_out
    template = r._last_frame[r.hop_out:r.hop_out + overlap].mean(axis=1)
    mono = region.mean(axis=1).astype(np.float64)
    max_start = region.shape[0] - r.frame_size
    center = max_start // 2
    lo, hi = max(0, center - r.search_radius), min(max_start, center + r.search_radius)
    scores = {}
    for i in range(lo, hi + 1):
        w = mono[i:i + overlap]
        scores[i] = (w @ template) / (np.sqrt((w @ w) * (template @ template)) + 1e-9)
    assert scores[got] >= max(scores.values()) - 1e-6
