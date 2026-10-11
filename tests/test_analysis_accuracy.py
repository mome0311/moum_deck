"""BPM + beat-grid accuracy on synthetic tracks with a known tempo and a known first kick.

The tracks have realistic ingredients (kick with a click and a decaying sub sweep, offbeat
and 16th hats, swing, a bass line, a bass-only intro) because the old analysis failed on
exactly those: it locked onto the offbeat hats (half-beat offset) and mis-folded octaves."""
import numpy as np
import pytest

from moum_deck.audio.analysis import detect_bpm_and_grid

SR = 44100


def _kick(attack_ms=1.0, click=True):
    n = int(SR * 0.25)
    t = np.arange(n) / SR
    phase = 2 * np.pi * (48 * t + (160 - 48) * 0.03 * (1 - np.exp(-t / 0.03)))
    y = np.sin(phase) * np.exp(-t / 0.09)
    a = max(1, int(attack_ms * 1e-3 * SR))
    y[:a] *= np.linspace(0, 1, a)
    if click:
        m = int(0.004 * SR)
        y[:m] += np.random.default_rng(1).standard_normal(m) * np.exp(-np.arange(m) / (0.001 * SR)) * 0.25
    return y.astype(np.float32)


def _hat():
    n = int(SR * 0.06)
    y = np.diff(np.diff(np.random.default_rng(2).standard_normal(n), prepend=0), prepend=0)
    return (y * np.exp(-np.arange(n) / (0.012 * SR)) * 0.12).astype(np.float32)


def _track(bpm, dur=45.0, first=0.137, intro=0.0, swing=0.0, attack_ms=1.0, click=True,
           hats=True, kicks=True):
    """Returns (stereo, true time of the first kick, mod one beat period)."""
    n = int(dur * SR)
    x = np.zeros(n, np.float32)
    p = 60.0 / bpm
    k, h = _kick(attack_ms, click), _hat()

    def put(sig, t, gain=1.0):
        i = int(round(t * SR))
        if 0 <= i < n:
            e = min(n, i + len(sig))
            x[i:e] += gain * sig[:e - i]

    first_on = None
    for b in range(int((dur - first) / p) + 1):
        t = first + b * p
        if t < intro:
            continue
        first_on = t if first_on is None else first_on
        if kicks:
            put(k, t)
        if hats:
            put(h, t + p / 2)
            put(h, t + p / 4 + swing * p / 4, 0.5)
            put(h, t + 3 * p / 4 + swing * p / 4, 0.5)
    tt = np.arange(n) / SR
    gate = ((tt - first) % p) / p
    x += (0.15 * np.sin(2 * np.pi * 55 * tt) * (gate > 0.25)).astype(np.float32)   # bass, also in the intro
    x = np.clip(x, -1, 1)
    return np.column_stack([x, x]), first_on % p


def _phase_err_ms(grid, true_first):
    p = grid.beat_period_sec
    return ((grid.first_beat_sec - true_first + p / 2) % p - p / 2) * 1000.0


@pytest.mark.parametrize("bpm", [95.0, 122.0, 126.5, 128.0, 130.3, 140.0, 174.0])
def test_tempo_and_phase_on_kicks_with_offbeat_hats_and_intro(bpm):
    stereo, true_first = _track(bpm, intro=8.0, swing=0.3)
    grid = detect_bpm_and_grid(stereo, SR)
    assert abs(grid.bpm - bpm) <= 0.02
    assert abs(_phase_err_ms(grid, true_first)) < 5.0        # old code: on the hats, ~half a beat off


def test_phase_is_on_the_kick_not_on_louder_offbeat_hats():
    stereo, true_first = _track(124.0, first=0.31)
    grid = detect_bpm_and_grid(stereo, SR)
    assert abs(_phase_err_ms(grid, true_first)) < 5.0
    assert abs(grid.beat_period_sec - 60.0 / 124.0) < 1e-4


@pytest.mark.parametrize("attack_ms", [5.0, 10.0])
def test_phase_of_soft_clickless_sub_kicks(attack_ms):
    stereo, true_first = _track(128.0, first=0.2, attack_ms=attack_ms, click=False, hats=False)
    grid = detect_bpm_and_grid(stereo, SR)
    assert grid.bpm == 128.0
    assert abs(_phase_err_ms(grid, true_first)) < 8.0


def test_non_integer_tempo_and_grid_does_not_drift_over_a_long_track():
    stereo, true_first = _track(126.5, dur=120.0, first=0.05)
    grid = detect_bpm_and_grid(stereo, SR)
    assert abs(grid.bpm - 126.5) <= 0.02
    beats = grid.beat_times(120.0)
    true = true_first + np.arange(len(beats)) * 60.0 / 126.5
    assert np.max(np.abs(beats - true)) < 0.012      # first and last beat both within 12 ms


def test_kickless_track_falls_back_to_onsets_above_the_kick_band():
    n = 40 * SR
    x = np.zeros(n, np.float32)
    p = 60.0 / 124.0
    pluck = (np.sin(2 * np.pi * 880 * np.arange(int(0.2 * SR)) / SR)
             * np.exp(-np.arange(int(0.2 * SR)) / (0.05 * SR)) * 0.5).astype(np.float32)
    t = 0.3
    while t < 38:
        i = int(round(t * SR))
        x[i:i + len(pluck)] += pluck
        t += p
    grid = detect_bpm_and_grid(np.column_stack([x, x]), SR)
    assert abs(grid.bpm - 124.0) <= 0.02
    assert abs(_phase_err_ms(grid, 0.3 % p)) < 8.0


def test_silence_and_noise_do_not_crash():
    silence = np.zeros((SR * 10, 2), np.float32)
    assert detect_bpm_and_grid(silence, SR).bpm == 120.0
    noise = (np.random.default_rng(0).standard_normal((SR * 10, 2)) * 0.1).astype(np.float32)
    grid = detect_bpm_and_grid(noise, SR)
    assert 60.0 <= grid.bpm <= 200.0 and grid.beat_period_sec > 0
    assert detect_bpm_and_grid(noise[:SR], SR).bpm == 120.0      # too short to analyse
