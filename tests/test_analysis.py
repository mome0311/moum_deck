import numpy as np

from moum_deck.audio.analysis import compute_waveform, detect_bpm_and_grid, detect_key


def _click_track(bpm=128.0, sr=44100, dur=20.0):
    period = 60.0 / bpm
    n = int(sr * dur)
    sig = np.zeros(n, dtype=np.float32)
    click_len = int(0.03 * sr)
    click = np.hanning(click_len).astype(np.float32)
    beat = 0.05
    while beat < dur:
        idx = int(beat * sr)
        end = min(n, idx + click_len)
        sig[idx:end] += click[: end - idx]
        beat += period
    return np.column_stack([sig, sig]), sr


def test_bpm_detection_close_to_true_tempo():
    stereo, sr = _click_track(bpm=128.0)
    grid = detect_bpm_and_grid(stereo, sr)
    assert abs(grid.bpm - 128.0) < 3.0


def test_beatgrid_beat_times_are_evenly_spaced():
    stereo, sr = _click_track(bpm=120.0)
    grid = detect_bpm_and_grid(stereo, sr)
    times = grid.beat_times(duration_sec=10.0)
    diffs = np.diff(times)
    assert np.allclose(diffs, grid.beat_period_sec, atol=1e-6)


def test_key_detection_identifies_a_minor_chord():
    sr = 44100
    t = np.arange(int(sr * 6)) / sr
    chord = (0.3 * np.sin(2 * np.pi * 220.0 * t)
             + 0.3 * np.sin(2 * np.pi * 261.63 * t)
             + 0.3 * np.sin(2 * np.pi * 329.63 * t)).astype(np.float32)
    stereo = np.column_stack([chord, chord])
    key = detect_key(stereo, sr)
    assert key.pitch_class == 9  # A
    assert key.is_major is False
    assert key.camelot == "8A"


def test_waveform_shape_and_range():
    stereo, sr = _click_track(bpm=128.0, dur=5.0)
    wf = compute_waveform(stereo, sr, bucket_size=512)
    assert wf.peaks.shape[1] == 4
    assert wf.peaks.dtype == np.uint8
    assert wf.peaks.shape[0] == len(stereo) // 512


def test_bpm_is_precise_and_folded_into_the_dance_range():
    # half-tempo (71.8) used to win and integer frame lags quantised ~140 BPM in ~4 BPM steps
    stereo, sr = _click_track(bpm=143.6, dur=30.0)
    assert abs(detect_bpm_and_grid(stereo, sr).bpm - 143.6) < 0.1
    stereo, sr = _click_track(bpm=71.8, dur=30.0)
    assert abs(detect_bpm_and_grid(stereo, sr).bpm - 143.6) < 0.1
    stereo, sr = _click_track(bpm=128.0, dur=30.0)
    assert detect_bpm_and_grid(stereo, sr).bpm == 128.0          # integer snap


def test_beat_grid_phase_lands_on_the_clicks():
    stereo, sr = _click_track(bpm=124.0, dur=30.0)   # first click at 0.05 s
    grid = detect_bpm_and_grid(stereo, sr)
    assert abs(grid.first_beat_sec - 0.05) < 0.01
