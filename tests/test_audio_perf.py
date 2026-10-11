"""The real-time optimisations of the audio path: each optimised routine is compared with
its straightforward reference (tests/_audio_reference.py) on random input, plus a few
behavioural checks (FX tails of stopped decks, fresh output arrays, GIL switch interval)
and a generous 4-deck performance smoke test."""
import time

import numpy as np
import pytest

import _audio_reference as ref
import _audio_scenarios as scn
from moum_deck.audio import dsp, effects, stretch
from moum_deck.audio.dsp import DeckChain, LevelMeter, SweepFilter, ThreeBandEQ, soft_limiter
from moum_deck.audio.stretch import VariableRateReader

SR = 44100


# ---- delay lines / reverb -----------------------------------------------------------------
@pytest.mark.parametrize("size,blocks", [(1000, [256, 100, 700, 999, 1, 512]), (9000, [512] * 40)])
def test_delay_line_matches_modulo_reference(size, blocks):
    rng = np.random.default_rng(1)
    new, old = effects._DelayLine(size), ref.RefDelayLine(size)
    for n in blocks:
        delay = int(rng.integers(1, max(2, size - n)))
        assert np.array_equal(new.read(delay, n), old.read(delay, n))
        block = rng.standard_normal((n, 2))
        new.write(block)
        old.write(block)
        assert new.pos == old.pos
    assert np.array_equal(new.buf, old.buf)


def test_delay_line_write_longer_than_the_line_keeps_the_newest_samples():
    rng = np.random.default_rng(2)
    new, old = effects._DelayLine(300), ref.RefDelayLine(300)
    for n in (50, 700, 300, 1000):
        block = rng.standard_normal((n, 2))
        new.write(block)
        old.write(block)          # element by element into a modulo index: the last write wins
        assert new.pos == old.pos
        assert np.array_equal(new.buf, old.buf)


@pytest.mark.parametrize("delay", [64, 300, 1116, 5000])
def test_feedback_delay_matches_reference(delay):
    rng = np.random.default_rng(3)
    new, old = effects._DelayLine(delay + 8192), ref.RefDelayLine(delay + 8192)
    for n in (256, 512, 256, 512, 1000):
        x = rng.standard_normal((n, 2)) * 0.3
        a = effects._feedback_delay(new, x, delay, 0.7)
        b = ref.ref_feedback_delay(old, x, delay, 0.7)
        assert np.allclose(a, b, atol=1e-12)


@pytest.mark.parametrize("block", [64, 256, 512, 2048])
@pytest.mark.parametrize("amount", [0.05, 0.5, 1.0])
def test_reverb_matches_reference(block, amount):
    rng = np.random.default_rng(4)
    rv = effects.Reverb(SR)
    state = {"combs": [ref.RefDelayLine(d + 8192) for d in rv.comb_delays],
             "aps": [ref.RefDelayLine(d + 8192) for d in rv.ap_delays]}
    for _ in range(12):
        x = rng.standard_normal((block, 2)) * 0.3
        assert np.allclose(rv.process(x.copy(), 120.0, amount),
                           ref.ref_reverb(rv, x, amount, state), atol=1e-12)


# ---- EQ + filter in one cascade -----------------------------------------------------------
def _chain_vs_separate(raw_ok: bool):
    rng = np.random.default_rng(5)
    eq, sweep = ThreeBandEQ(samplerate=SR), SweepFilter(samplerate=SR)
    chain = DeckChain(eq, sweep)
    if not raw_ok:
        chain._raw_ok = False
    eq2, sweep2 = ThreeBandEQ(samplerate=SR), SweepFilter(samplerate=SR)   # the same, run one by one
    settings = [((0, 0, 0), 0.0), ((0.4, -0.5, 0.3), 0.0), ((0.4, -0.5, 0.3), 0.5), ((0, 0, 0), 0.5),
                ((0, 0, 0), -0.6), ((-1, 0.2, 0.9), -0.9), ((0, 0, 0), 0.0), ((0, 0, 0), 0.0)] * 2
    for k, (gains, pos) in enumerate(settings):
        for target_eq, target_sweep in ((eq, sweep), (eq2, sweep2)):
            target_eq.low_gain, target_eq.mid_gain, target_eq.high_gain = gains
            target_eq.update()
            target_sweep.position = pos
            target_sweep.update()
        for _ in range(3):
            x = (rng.standard_normal((256, 2)) * 0.3).astype(np.float32)
            got = chain.process(x)
            want = sweep2.process(eq2.process(x))
            assert got.dtype == np.float64 and got.shape == want.shape
            assert np.allclose(got, want, atol=1e-10), f"step {k}"


def test_deck_chain_matches_eq_then_filter_compiled_cascade():
    _chain_vs_separate(raw_ok=True)


def test_deck_chain_matches_eq_then_filter_public_sosfilt_fallback():
    _chain_vs_separate(raw_ok=False)


def test_deck_chain_uses_the_fast_path_when_scipy_has_it():
    if dsp._sosfilt_raw is None:
        pytest.skip("this scipy has no compiled _sosfilt")
    eq, sweep = ThreeBandEQ(samplerate=SR, low_gain=0.5), SweepFilter(samplerate=SR, position=0.5)
    eq.update()
    sweep.update()
    chain = DeckChain(eq, sweep)
    chain.process(np.zeros((256, 2), dtype=np.float32))
    assert chain._raw_ok


# ---- sinc varispeed -----------------------------------------------------------------------
@pytest.mark.parametrize("start,rate", [(50000.3, 1.03), (50000.0, 0.7), (50000.9, 3.5), (50000.5, -1.5),
                                          (3.2, 1.0), (-20.0, 1.2), (1_999_900.0, 1.4), (500.5, -4.0)])
def test_sinc_read_matches_reference_including_track_edges(start, rate):
    rng = np.random.default_rng(6)
    source = rng.standard_normal((2_000_000, 2)).astype(np.float32)
    for frames in (1, 17, 256, 512):
        pos = start + np.arange(frames) * rate
        assert np.allclose(stretch._sinc_read(source, pos, rate), ref.ref_sinc_read(source, pos, rate), atol=1e-6)


def test_read_ramp_matches_linspace_positions():
    source = np.random.default_rng(7).standard_normal((300_000, 2)).astype(np.float32)
    r = VariableRateReader(source, SR)
    r.seek(100_000.0)
    out = r.read_ramp(0.5, -2.0, 512)
    steps = np.linspace(0.5, -2.0, 512)
    positions = 100_000.0 + np.concatenate([[0.0], np.cumsum(steps[:-1])])
    assert np.allclose(out, ref.ref_sinc_read(source, positions, 2.0), atol=1e-6)
    assert abs(r.position - (positions[-1] + steps[-1])) < 1e-6


# ---- WSOLA correlation -----------------------------------------------------------------------
def test_best_match_offset_equals_fftconvolve_version():
    rng = np.random.default_rng(8)
    t = np.arange(SR * 10) / SR
    source = np.column_stack([np.sin(2 * np.pi * 110 * t) + 0.3 * rng.standard_normal(len(t)),
                              np.sin(2 * np.pi * 165 * t) + 0.3 * rng.standard_normal(len(t))]).astype(np.float32)
    r = VariableRateReader(source, SR)
    r.set_keylock(True)
    r.set_rate(0.93)
    r.seek(60000.0)
    position = 60000.0
    for _ in range(25):
        _, position = r._next_wsola_hop(position)
        start = int(round(position)) - r.search_radius
        region = source[start:start + r.frame_size + 2 * r.search_radius]
        assert r._best_match_offset(region) == ref.ref_best_match_offset(r, region)


# ---- meters / limiter -------------------------------------------------------------------------
@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_level_meter_matches_formula(dtype):
    rng = np.random.default_rng(9)
    for n in (1, 64, 512):
        block = (rng.standard_normal((n, 2)) * 0.2).astype(dtype)
        m = LevelMeter()
        m.update(block, SR)
        peak, rms = ref.ref_meter(block)
        assert m.peak_db == pytest.approx(20 * np.log10(max(peak, 1e-6)), abs=1e-4)
        assert m.rms_db == pytest.approx(20 * np.log10(max(rms, 1e-6)), abs=1e-4)
    silent = LevelMeter()
    silent.update(np.zeros((64, 2), dtype=dtype), SR)
    assert silent.peak_db == pytest.approx(-120.0)


def test_level_meter_accepts_non_contiguous_blocks():
    block = np.random.default_rng(10).standard_normal((2, 512)).astype(np.float32).T
    m = LevelMeter()
    m.update(block, SR)
    assert m.peak_db == pytest.approx(20 * np.log10(np.abs(block).max()), abs=1e-4)


def test_soft_limiter_is_tanh_and_does_not_touch_its_input():
    x = np.linspace(-3, 3, 1001).reshape(-1, 1).repeat(2, axis=1).astype(np.float32)
    x0 = x.copy()
    y = soft_limiter(x)
    assert np.array_equal(x, x0)
    assert np.allclose(y, np.tanh(x0 / 0.98) * 0.98, atol=1e-6)


# ---- mixer behaviour ------------------------------------------------------------------------------
def test_tick_returns_fresh_arrays():
    m = scn.build("mixed")
    a, ca = m.tick(256)
    keep = a.copy()
    kept_cue = ca["A"].copy()
    m.tick(256)
    assert np.array_equal(a, keep) and np.array_equal(ca["A"], kept_cue)


def test_fx_tail_keeps_ringing_after_the_deck_stops():
    m = scn.build("plain")
    for d in "234":
        m.decks[d].pause()
    m.channels["1"].xfader_assign = scn.XfaderAssign.THRU
    m.decks["1"].filter.position = 0.6          # knob away from the centre: FX engaged
    m.decks["1"].filter.update()
    m.fx.selected = 1                           # reverb
    for _ in range(8):
        m.tick(512)
    m.decks["1"].pause()
    master, _ = m.tick(512)
    assert np.abs(master).max() > 1e-4          # the reverb tail, not silence
    m.fx.selected = None
    master, _ = m.tick(512)
    assert np.abs(master).max() == 0.0


def test_stopped_decks_are_silent_in_the_mix():
    m = scn.build("plain")
    for d in "1234":
        m.decks[d].pause()
    master, cues = m.tick(512)
    assert np.abs(master).max() == 0.0
    assert all(np.abs(c).max() == 0.0 for c in cues.values())


# ---- app-level settings -----------------------------------------------------------------------------
def test_gil_switch_interval_is_below_one_millisecond():
    from moum_deck import main
    # on Windows a timed wait of 1 ms or more is far too coarse for a real-time audio thread
    assert 0 < main.GIL_SWITCH_INTERVAL_SEC < 0.001


# ---- performance smoke test -----------------------------------------------------------------------
@pytest.mark.parametrize("block", [256, 512])
def test_four_deck_worst_case_tick_has_big_headroom(block):
    """Keylock, tempo, EQ, filter, reverb on every channel, cue buses: the mean tick must
    stay far below the buffer period (about a tenth on a normal machine; the bound is
    deliberately loose so a busy machine does not make it flaky)."""
    m = scn.build("mixed")
    m.fx.selected = 1
    for _ in range(20):
        m.tick(block)
    times = []
    for _ in range(150):
        t0 = time.perf_counter()
        m.tick(block)
        times.append(time.perf_counter() - t0)
    period = block / SR
    assert float(np.mean(times)) < 0.5 * period


@pytest.mark.parametrize("low_gain,position", [(0.5, 0.0), (1.0, 0.5)])
def test_deck_chain_fast_path_survives_eq_only_and_filter_only(low_gain, position):
    """A sub-range of sections is a non-contiguous state view: it must not drop the
    compiled path for good (EQ-only / filter-only is the most common case)."""
    if dsp._sosfilt_raw is None:
        pytest.skip("this scipy has no compiled _sosfilt")
    eq, sweep = ThreeBandEQ(samplerate=SR, low_gain=low_gain), SweepFilter(samplerate=SR, position=position)
    eq.update()
    sweep.update()
    chain = DeckChain(eq, sweep)
    for _ in range(6):
        chain.process(np.random.default_rng(0).standard_normal((256, 2)).astype(np.float32) * 0.1)
    assert chain._raw_ok
