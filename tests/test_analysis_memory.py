"""The chunked analysis (audio/analysis.py) must give the same results as the old whole-signal
implementation (frozen in tests/_analysis_reference.py) and must not hold several full-length
float64 copies of the track: a recorded 1-2 hour mix used to need ~13 GB (DEC-89)."""
import tracemalloc

import numpy as np
import pytest

import _analysis_reference as ref
import test_analysis_accuracy as acc
from moum_deck.audio import analysis as new

SR = 44100


def _noise(seconds, seed=3):
    rng = np.random.default_rng(seed)
    x = (rng.standard_normal((int(seconds * SR), 2)) * 0.1).astype(np.float32)
    return x


def _assert_same(x, sr=SR):
    g0, g1 = ref.detect_bpm_and_grid(x, sr), new.detect_bpm_and_grid(x, sr)
    assert round(g1.bpm, 3) == round(g0.bpm, 3)
    assert abs(g1.first_beat_sec - g0.first_beat_sec) < 1e-4
    assert abs(g1.beat_period_sec - g0.beat_period_sec) < 1e-6
    k0, k1 = ref.detect_key(x, sr), new.detect_key(x, sr)
    assert (k1.pitch_class, k1.is_major) == (k0.pitch_class, k0.is_major)
    w0, w1 = ref.compute_waveform(x, sr), new.compute_waveform(x, sr)
    assert w0.peaks.shape == w1.peaks.shape
    assert np.abs(w0.peaks.astype(int) - w1.peaks.astype(int)).max(initial=0) <= 1
    d0, d1 = ref.compute_waveform_detail(x, sr), new.compute_waveform_detail(x, sr)
    assert d0.shape == d1.shape
    assert np.abs(d0.astype(int) - d1.astype(int)).max(initial=0) <= 1


@pytest.mark.parametrize("kwargs", [
    dict(bpm=128, dur=40.0, first=0.137),
    dict(bpm=140, dur=40.0, first=0.2, intro=8.0, swing=0.3),
    dict(bpm=124, dur=40.0, first=0.05, kicks=False),
])
def test_chunked_matches_reference_on_synthetic_tracks(kwargs):
    x, _ = acc._track(**kwargs)
    _assert_same(x)


def test_chunked_matches_reference_across_block_boundaries():
    """4.5 min: several analysis blocks and more than one Hilbert block."""
    x, _ = acc._track(126, dur=270.0, first=0.11)
    _assert_same(x)


def test_chunked_matches_reference_on_mono_noise_and_odd_lengths():
    mono = _noise(30.0)[:, 0].copy()
    _assert_same(mono)
    odd = _noise(30.0)[:1_234_567]          # not a multiple of any block / bucket / hop size
    _assert_same(odd)
    _assert_same(np.zeros((SR * 6, 2), np.float32))


def test_chunked_waveforms_match_on_tiny_and_non_finite_input():
    for n in (0, 1, 100, 300):
        x = _noise(1.0)[:n]
        for f in ("compute_waveform", "compute_waveform_detail"):
            a, b = getattr(ref, f)(x, SR), getattr(new, f)(x, SR)
            a = getattr(a, "peaks", a)
            b = getattr(b, "peaks", b)
            assert np.array_equal(a, b)
    x = _noise(3.0)
    x[1000, 0] = np.nan
    x[5000, 1] = np.inf
    w0, w1 = ref.compute_waveform(x, SR), new.compute_waveform(x, SR)
    assert np.array_equal(w0.peaks, w1.peaks)
    assert np.array_equal(ref.compute_waveform_detail(x, SR), new.compute_waveform_detail(x, SR))


def test_decimator_and_zero_phase_filter_equal_scipy():
    from scipy.signal import butter, resample_poly, sosfiltfilt

    x = np.random.default_rng(0).standard_normal(3 * new._CHUNK + 12345).astype(np.float32)
    dec = new._Decimator(len(x))
    for s in range(0, len(x), new._CHUNK):
        dec.push(x[s:s + new._CHUNK], s + new._CHUNK >= len(x))
    assert np.allclose(dec.out, resample_poly(x, 1, 8), atol=1e-6)
    sos = butter(2, 0.05, btype="low", output="sos")
    y = x[:900_000]
    assert np.allclose(new._zero_phase(sos, y), sosfiltfilt(sos, y), atol=1e-9)


def test_peak_memory_of_analysis_is_small_next_to_the_track():
    """5 min stereo float32 = 100 MB. The old code peaked at ~600 MB here (6x the track); the
    block-wise one needs well under the track size on top. Budget: 0.8x the track + 20 MB (the old code: ~4x)."""
    x, _ = acc._track(128, dur=300.0, first=0.137)
    track_mb = x.nbytes / 2**20
    tracemalloc.start()
    try:
        g = new.analyse_beat_grid(x, SR)       # detect_bpm_and_grid + bar lines / octave
        new.detect_key(x, SR)
        new.compute_waveform(x, SR)
        new.compute_waveform_detail(x, SR)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert g.bpm == 128.0
    assert peak / 2**20 < 0.8 * track_mb + 20, f"peak {peak / 2**20:.0f} MB for a {track_mb:.0f} MB track"
